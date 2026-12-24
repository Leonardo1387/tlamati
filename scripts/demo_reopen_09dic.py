"""Demo ad-hoc (handoff 09-dic, definición de terminado #3) — SIN app externa.

Escenario: el "humano" pega un nombre de objeto desde la app y rechaza la
solución anterior ("sigue mal"). Se verifica en el transcript:
1. El scan del mensaje de usuario inyecta el advisory de RECHAZO HUMANO con
   la regla "NO crees una skill nueva" + source_session auditable.
2. El agente (FakeProvider guionado) hace patch sobre la skill ORIGINAL.
3. Al cierre, el juez ve el rechazo (extracto incluye mensajes de usuario).
4. Resultado: skill original PARCHEADA (no una paralela), status unverified.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from tlamati.context.budget import Budget
from tlamati.core.loop import run_loop
from tlamati.core.messages import (
    Event,
    Message,
    MessageEnd,
    TextDelta,
    ToolCallArgsDelta,
    ToolCallStart,
    Usage,
)
from tlamati.memory.session_close import close_session
from tlamati.memory.skill_author import make_skill_authoring_tools, user_skill_root
from tlamati.memory.skill_triggers import SkillTriggerInjector
from tlamati.memory.skills import SkillLibrary, default_skill_roots
from tlamati.providers.base import ToolSpec
from tlamati.tools.registry import Registry

HUMAN_MSG = (
    "El actor SM_CuadroArteAbstracto_UAID_00FA12 sigue mal — la sesión anterior "
    "dijo que lo arregló y no hizo nada. Receta del experto: BORRA el actor, "
    "re-impórtalo con el FBX FIX (malla cerrada), y re-asigna los materiales "
    "MI_arte_abstracto_sala_0/1 por slot (el swap pierde los overrides)."
)


class FakeProvider:
    """Guion: turno 1 = patch a la skill original; turno 2 = cierre honesto."""

    model = "fake-demo"

    def __init__(self) -> None:
        self.calls: list[list[Message]] = []
        self.turns = [
            [
                (
                    "tool",
                    "c1",
                    "skill_manage",
                    {
                        "action": "patch",
                        "name": "fix-cuadro-demo",
                        "old_string": "MOVÍ el actor y quedó arreglado.",
                        "new_string": (
                            "RECETA DEL EXPERTO (corrección humana 09-dic): BORRAR el "
                            "actor, re-importar con FBX FIX (malla cerrada), re-asignar "
                            "MIs por slot (el swap pierde overrides), scale 100->1."
                        ),
                    },
                )
            ],
            [
                (
                    "text",
                    "Listo: parcheé la skill ORIGINAL fix-cuadro-demo con la receta del experto.",
                )
            ],
        ]

    async def stream(
        self, messages: Sequence[Message], tools: Sequence[ToolSpec] = ()
    ) -> AsyncIterator[Event]:
        self.calls.append(list(messages))
        script = self.turns.pop(0) if self.turns else [("text", "fin")]
        has_tools = False
        for step in script:
            if step[0] == "text":
                yield TextDelta(text=str(step[1]))
            elif step[0] == "tool":
                tid, name, args = str(step[1]), str(step[2]), step[3]
                yield ToolCallStart(id=tid, name=name)
                yield ToolCallArgsDelta(id=tid, args_json=json.dumps(args))
                has_tools = True
        yield MessageEnd(
            stop_reason="tool_use" if has_tools else "end_turn",
            usage=Usage(input_tokens=10, output_tokens=5),
        )


class FakeJudge:
    """Juez que devuelve keep + revert (la red de Pieza B)."""

    async def summarize(self, transcript: str) -> tuple[str | None, Usage]:
        print("\n=== EL JUEZ VE ESTE EXTRACTO (primeros 800 chars) ===")
        print(transcript[:800])
        print("=== FIN EXTRACTO ===\n")
        assert "sigue mal" in transcript, "el juez DEBE ver el rechazo humano"
        return json.dumps(
            {
                "verdicts": [
                    {
                        "name": "fix-cuadro-demo",
                        "verdict": "candidate",
                        "reason": "parcheada con receta de experto, falta validación en motor",
                    }
                ],
                "revert_unverified": ["fix-cuadro-demo"],
            }
        ), Usage(input_tokens=5, output_tokens=5)


async def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="tlamati-demo-"))
    fake_home = tmp / "home"
    (fake_home / ".local" / "share" / "tlamati").mkdir(parents=True)
    Path.home = staticmethod(lambda: fake_home)  # type: ignore[assignment]

    roots = default_skill_roots(tmp / "proj", [])
    lib = SkillLibrary(roots)
    uroot = user_skill_root(roots)
    uroot.mkdir(parents=True, exist_ok=True)

    # skill ORIGINAL (sesión anterior): afirma haber arreglado el cuadro — falso.
    # Nace unverified (regla Pieza A: destilada de auto-reporte, nunca validada).
    d = uroot / "fix-cuadro-demo"
    d.mkdir(parents=True)
    before = (
        "---\n"
        "name: fix-cuadro-demo\n"
        "description: Arreglo del cuadro arte abstracto sala demo\n"
        "status: unverified\n"
        "triggers:\n"
        "  - cuadro\n"
        "  - SM_Cuadro\n"
        "  - MI_arte_abstracto\n"
        "provenance:\n"
        "  source_session: 20261209-182609-32af2cb5\n"
        "---\n\n"
        "# fix-cuadro-demo\n\n"
        "MOVÍ el actor y quedó arreglado.\n"
    )
    (d / "SKILL.md").write_text(before, encoding="utf-8")
    lib.rescan()

    inj = SkillTriggerInjector(lib)
    tools = make_skill_authoring_tools(lib, uroot, {"session_id": "20261210-demo", "cwd": str(tmp)})
    registry = Registry(tools, skill_triggers=inj)
    provider = FakeProvider()

    result = await run_loop(
        provider,
        system="Eres tlamati (demo).",
        user_prompt=HUMAN_MSG,
        tools=registry,
        budget=Budget(100_000),
    )
    print(f"stop_reason={result.stop_reason} turns={result.turns}")
    first_user = result.history[0].content
    assert "RECHAZO HUMANO" in first_user, "el advisory debe viajar en el primer user msg"
    print("\n=== PRIMER MENSAJE USER (aviso de reopen inyectado) ===")
    print(first_user[:1200])

    report = await close_session(
        library=lib,
        user_root=uroot,
        mem_store=None,
        summarizer=FakeJudge(),
        messages=result.history,
        session_id="20261210-demo",
        run_dream=False,
    )
    print("\n=== REPORTE DE CIERRE ===")
    print(report.human())

    after = (d / "SKILL.md").read_text(encoding="utf-8")
    print("\n=== SKILL.md ANTES ===\n" + before)
    print("=== SKILL.md DESPUÉS ===\n" + after)

    assert "RECETA DEL EXPERTO" in after, "la corrección del experto quedó en la ORIGINAL"
    assert "status: unverified" in after, "revert-status del juez aplicado"
    assert lib.get("fix-cuadro-demo") is not None
    # NO se creó ninguna skill paralela (s28 añadió la raíz builtin del
    # paquete — p.ej. `handoff` — que no cuenta como paralela del usuario).
    from tlamati.memory.skills import builtin_skill_root

    names = [s.name for s in lib.catalog() if not str(s.path).startswith(str(builtin_skill_root()))]
    assert names == ["fix-cuadro-demo"], f"paralelas inesperadas: {names}"

    # evidencia de la demo (transcript + SKILL.md antes/después) en el tmp de la corrida
    out = tmp / "evidencia"
    out.mkdir(parents=True, exist_ok=True)
    (out / "SKILL_antes.md").write_text(before, encoding="utf-8")
    (out / "SKILL_despues.md").write_text(after, encoding="utf-8")
    transcript = "\n\n".join(
        f"[{m.role}] {m.content or ''}"
        + "".join(
            f"\n  tool_call: {tc.name} {json.dumps(tc.arguments, ensure_ascii=False)[:300]}"
            for tc in m.tool_calls
        )
        for m in result.history
    )
    (out / "transcript.txt").write_text(transcript, encoding="utf-8")
    print(f"\nDEMO OK — evidencia en {out}")


if __name__ == "__main__":
    asyncio.run(main())
