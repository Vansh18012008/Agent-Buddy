"""Replaceable agent CLI adapters (Antigravity and Copilot)."""

from __future__ import annotations

import json
import shutil
import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class AgentResult:
    """Normalized result from an agent CLI invocation."""

    status: str
    answer: str
    session_id: str | None
    token_usage: dict[str, int] | None
    duration_seconds: float | None = None
    exit_code: int = 0


class AgentAdapter(ABC):
    """Abstract adapter for invoking an unmodified coding agent CLI."""

    max_parallel: int = 1

    @abstractmethod
    def run(self, task: str, workdir: Path, timeout: int = 300) -> AgentResult:
        """Execute task in workdir with timeout seconds and return AgentResult."""


class AntigravityAdapter(AgentAdapter):
    """Adapter for the Antigravity CLI (`agy -p --output-format stream-json`)."""

    def __init__(
        self,
        *,
        executable: str = "agy",
        max_parallel: int = 1,
        skip_permissions: bool = False,
        settings_json: str | None = None,
    ) -> None:
        self.executable = executable
        self.max_parallel = max_parallel
        self.skip_permissions = skip_permissions
        self.settings_json = settings_json

    def run(self, task: str, workdir: Path, timeout: int = 300) -> AgentResult:
        cmd = [
            self.executable,
            "-p",
            task,
            "--output-format",
            "stream-json",
            "--print-timeout",
            f"{timeout}s",
        ]
        if self.skip_permissions:
            cmd.append("--dangerously-skip-permissions")
        if self.settings_json:
            cmd.extend(["--settings", self.settings_json])

        if shutil.which(self.executable) is None:
            return AgentResult(
                status="UNAVAILABLE",
                answer=f"Antigravity executable not found: {self.executable}",
                session_id=None,
                token_usage=None,
                exit_code=127,
            )
        try:
            proc = subprocess.run(
                cmd,
                cwd=workdir,
                text=True,
                capture_output=True,
                timeout=timeout + 30,
            )
        except FileNotFoundError:
            return AgentResult(
                status="UNAVAILABLE",
                answer=f"Antigravity executable not found: {self.executable}",
                session_id=None,
                token_usage=None,
                exit_code=127,
            )
        except subprocess.TimeoutExpired:
            return AgentResult(
                status="TIMEOUT",
                answer="Antigravity CLI timed out.",
                session_id=None,
                token_usage=None,
                exit_code=124,
            )
        result_obj: dict[str, Any] = {}
        for line in proc.stdout.splitlines():
            line_s = line.strip()
            if not line_s:
                continue
            try:
                ev = json.loads(line_s)
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict) and ev.get("event") == "result":
                result_obj = ev.get("result") or {}

        usage = result_obj.get("usage")
        token_usage = (
            {
                "input_tokens": int(usage.get("input_tokens", 0) or 0),
                "output_tokens": int(usage.get("output_tokens", 0) or 0),
                "thinking_tokens": int(usage.get("thinking_tokens", 0) or 0),
                "cache_read_tokens": int(usage.get("cache_read_tokens", 0) or 0),
                "total_tokens": int(usage.get("total_tokens", 0) or 0),
            }
            if isinstance(usage, dict)
            else None
        )
        return AgentResult(
            status=str(result_obj.get("status", "ERROR" if proc.returncode != 0 else "SUCCESS")),
            answer=str(result_obj.get("response", proc.stdout)).strip(),
            session_id=result_obj.get("conversation_id"),
            token_usage=token_usage,
            duration_seconds=result_obj.get("duration_seconds"),
            exit_code=proc.returncode,
        )


class CopilotAdapter(AgentAdapter):
    """Adapter for GitHub Copilot CLI (`copilot -p`)."""

    def __init__(self, *, executable: str = "copilot", max_parallel: int = 1) -> None:
        self.executable = executable
        self.max_parallel = max_parallel

    def run(self, task: str, workdir: Path, timeout: int = 300) -> AgentResult:
        resolved = shutil.which(self.executable)
        if not resolved:
            return AgentResult(
                status="UNAVAILABLE",
                answer=f"Executable not found: {self.executable}",
                session_id=None,
                token_usage=None,
                exit_code=127,
            )

        cmd = [resolved, "-p", task, "--allow-all-tools"]
        try:
            proc = subprocess.run(
                cmd,
                cwd=workdir,
                input="n\n",
                text=True,
                capture_output=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return AgentResult(
                status="TIMEOUT",
                answer="Copilot CLI timed out.",
                session_id=None,
                token_usage=None,
                exit_code=124,
            )

        combined = (proc.stdout + "\n" + proc.stderr).strip()
        if "Install GitHub Copilot CLI?" in combined:
            return AgentResult(
                status="UNAVAILABLE",
                answer="Copilot CLI wrapper is not installed locally.",
                session_id=None,
                token_usage=None,
                exit_code=proc.returncode or 1,
            )

        return AgentResult(
            status="SUCCESS" if proc.returncode == 0 else "ERROR",
            answer=proc.stdout.strip(),
            session_id=None,
            token_usage=None,
            exit_code=proc.returncode,
        )
