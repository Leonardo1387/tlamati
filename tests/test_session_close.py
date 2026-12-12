"""Tests for C8 session close: provenance stamping, skill judge verdicts
(keep/candidate/discard->.archive), and the close_session pipeline contract
(independence, never-raises, no-op when nothing was touched)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tlamati.core.messages import Message, ToolCall, ToolResult, Usage
from tlamati.memory.session_close import (
    close_session,
    parse_judge_output,
    skills_touched_this_session,
)
from tlamati.memory.skill_author import make_skill_authoring_tools, user_skill_root
from tlamati.memory.skills import SkillLibrary, default_skill_roots


class _FakeSummarizer:
    def __init__(self, replies: list[str | None]) -> None:
        self.replies = replies
        self.calls: list[str] = []

    async def summarize(self, transcript: str) -> tuple[str | None, Usage]:
        self.calls.append(transcript)
        reply = self.replies.pop(0) if self.replies else None
        return reply, Usage(input_tokens=5, output_tokens=5)


def _tc(name: str, args: dict) -> ToolCall:
    return ToolCall(id=f"t-{name}-{len(args)}", name=name, arguments=args)


def _skill_msgs(*names: str) -> list[Message]:
    """Transcript where the assistant creates each named skill via the tool."""
    msgs = [Message(role="user", content="trabajo real con errores y fixes " * 10)]
    for n in names:
        msgs.append(
            Message(
                role="assistant",
                content=f"destilo {n}",
                tool_calls=(
                    _tc(
                        "skill_manage",
                        {
                            "action": "create",
                            "name": n,
                            "description": f"skill {n} probada",
                            "content": "# S\n\npasos",
                        },
                    ),
                ),
            )
        )
        msgs.append(
            Message(
                role="tool",
                tool_result=ToolResult(tool_call_id=msgs[-1].tool_calls[0].id, content="OK"),
            )
        )
    return msgs


@pytest.fixture
def wired(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_home = tmp_path / "home"
    (fake_home / ".local" / "share" / "tlamati").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    roots = default_skill_roots(tmp_path / "proj", [])
    lib = SkillLibrary(roots)
    uroot = user_skill_root(roots)
    tools = make_skill_authoring_tools(lib, uroot, {"session_id": "sess-A", "cwd": str(tmp_path)})
    return lib, uroot, {t.name: t for t in tools}


class TestProvenance:
    async def test_create_stamps_source_session(self, wired) -> None:
        lib, _uroot, tools = wired
        out = await tools["skill_manage"].run(
            {"action": "create", "name": "p1", "description": "d", "content": "b"}
        )
        assert out.startswith("OK")
        sk = lib.get("p1")
        assert sk is not None
        assert sk.provenance.get("source_session") == "sess-A"
        assert sk.provenance.get("created_by") == "session-distill"
        assert sk.provenance.get("cwd") != ""

    async def test_patch_stamps_touched_by(self, wired) -> None:
        lib, _uroot, tools = wired
        await tools["skill_manage"].run(
            {"action": "create", "name": "p2", "description": "d", "content": "body base"}
        )
        out = await tools["skill_manage"].run(
            {"action": "patch", "name": "p2", "old_string": "body base", "new_string": "body v2"}
        )
        assert out.startswith("OK")
        sk = lib.get("p2")
        assert sk is not None
        assert sk.provenance.get("touched_by") == ["sess-A"]
        assert "body v2" in sk.path.read_text()


class TestTouchedDetection:
    async def test_reads_tool_stream_not_narration(self, wired) -> None:
        _lib, uroot, tools = wired
        await tools["skill_manage"].run(
            {"action": "create", "name": "det", "description": "d", "content": "b"}
        )
        msgs = [
            Message(role="user", content="haz algo " * 30),
            Message(role="assistant", content="guardé la skill det (MENTIRA)"),
            Message(
                role="assistant",
                content="ok",
                tool_calls=(_tc("skill_manage", {"action": "create", "name": "det2"}),),
            ),
        ]
        # "det" was written in a DIFFERENT transcript; narration alone never counts.
        # "det2" has no file -> honest miss.
        assert skills_touched_this_session(msgs, uroot) == []
        assert skills_touched_this_session(_skill_msgs("det"), uroot) == ["det"]

    async def test_create_then_detect(self, wired) -> None:
        _lib, uroot, tools = wired
        msgs = _skill_msgs("alpha")
        await tools["skill_manage"].run(
            {"action": "create", "name": "alpha", "description": "d", "content": "b"}
        )
        assert skills_touched_this_session(msgs, uroot) == ["alpha"]


class TestJudgeParsing:
    def test_valid(self) -> None:
        raw = json.dumps(
            {
                "verdicts": [
                    {"name": "a", "verdict": "keep", "reason": "probada"},
                    {"name": "b", "verdict": "discard", "reason": "trivial"},
                ]
            }
        )
        vs, revert = parse_judge_output(raw)
        assert [v.verdict for v in vs] == ["keep", "discard"]
        assert revert == []

    def test_fences_and_junk(self) -> None:
        raw = 'va:\n```json\n{"verdicts": [{"name":"a","verdict":"candidate"}]}\n```'
        vs, _ = parse_judge_output(raw)
        assert vs[0].verdict == "candidate"

    def test_bad_verdict_dropped(self) -> None:
        assert parse_judge_output('{"verdicts":[{"name":"a","verdict":"maybe"}]}') == ([], [])

    def test_no_json_raises(self) -> None:
        with pytest.raises(ValueError):
            parse_judge_output("sin json aqui")

    def test_revert_unverified_parsed_and_sanitized(self) -> None:
        raw = json.dumps(
            {
                "verdicts": [{"name": "nueva", "verdict": "discard", "reason": "paralela"}],
                "revert_unverified": ["original", "Mala/CASE", "", "con espacio"],
            }
        )
        vs, revert = parse_judge_output(raw)
        assert vs[0].name == "nueva"
        assert revert == ["original"]


class TestClosePipeline:
    async def test_keep_clears_status_candidate_marks_discard_archives(self, wired) -> None:
        lib, uroot, tools = wired
        msgs = _skill_msgs("good", "meh", "trash")
        for n in ("good", "meh", "trash"):
            await tools["skill_manage"].run(
                {"action": "create", "name": n, "description": f"skill {n}", "content": "# b"}
            )
        fake = _FakeSummarizer(
            [
                json.dumps(
                    {
                        "verdicts": [
                            {"name": "good", "verdict": "keep", "reason": "r"},
                            {"name": "meh", "verdict": "candidate", "reason": "r"},
                            {"name": "trash", "verdict": "discard", "reason": "r"},
                        ]
                    }
                )
            ]
        )
        report = await close_session(
            library=lib,
            user_root=uroot,
            mem_store=None,
            summarizer=fake,
            messages=msgs,
            session_id="sess-A",
        )
        assert report.skipped_reason is None
        vmap = {v.name: v.verdict for v in report.verdicts}
        assert vmap == {"good": "keep", "meh": "candidate", "trash": "discard"}
        assert lib.get("good") is not None and lib.get("good").status == ""
        assert lib.get("meh") is not None and lib.get("meh").status == "candidate"
        assert lib.get("trash") is None  # archived -> invisible to scanner
        assert (uroot / ".archive" / "trash" / "SKILL.md").is_file()

    async def test_no_touched_skills_no_judge_call(self, wired) -> None:
        lib, uroot, _ = wired
        fake = _FakeSummarizer([])
        msgs = [
            Message(role="user", content="x " * 50),
            Message(
                role="assistant",
                content="ok",
                tool_calls=(_tc("terminal", {"command": "ls"}),),
            ),
        ]
        report = await close_session(
            library=lib,
            user_root=uroot,
            mem_store=None,
            summarizer=fake,
            messages=msgs,
            session_id="s",
        )
        assert fake.calls == []
        assert report.touched == ()

    async def test_judge_failure_leaves_skills_untouched(self, wired) -> None:
        lib, uroot, tools = wired
        msgs = _skill_msgs("keepme")
        await tools["skill_manage"].run(
            {"action": "create", "name": "keepme", "description": "d", "content": "b"}
        )
        fake = _FakeSummarizer(["totally not json"])
        report = await close_session(
            library=lib,
            user_root=uroot,
            mem_store=None,
            summarizer=fake,
            messages=msgs,
            session_id="s",
        )
        assert report.skipped_reason is not None
        assert lib.get("keepme") is not None  # never destroyed on judge hiccup

    async def test_dream_skipped_when_run_dream_false(self, wired) -> None:
        lib, uroot, tools = wired
        msgs = _skill_msgs("only")
        await tools["skill_manage"].run(
            {"action": "create", "name": "only", "description": "d", "content": "b"}
        )
        # single reply consumed by the judge; dream must NOT be called at all
        fake = _FakeSummarizer([json.dumps({"verdicts": [{"name": "only", "verdict": "keep"}]})])
        report = await close_session(
            library=lib,
            user_root=uroot,
            mem_store=object(),
            summarizer=fake,
            messages=msgs,
            session_id="s",
            run_dream=False,
        )
        assert report.dream is None
        assert len(fake.calls) == 1  # only the judge
