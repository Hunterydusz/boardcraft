"""生成门禁用临时清单（不入库产物，随跑随建）。

- `manifest-gap.json`：故意整科缺席（没有 tax），用来证明"缺适配器不中断"。
- `manifest-ready.json`：acc 标 ready，用来证明"有适配器时走适配器、不再 degraded"。
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIX = HERE / "fixtures"
BASE = {"endpoint_env": "BOARDCRAFT_LLM_BASE", "model_env": "BOARDCRAFT_LLM_MODEL",
        "key_env": "BOARDCRAFT_LLM_KEY", "timeout_env": "BOARDCRAFT_LLM_TIMEOUT"}


def _adapter(subject: str, ident: str, status: str) -> dict:
    return {"subject": subject, "id": ident, "status": status,
            "version": "0.0.0", "eval_snapshot": None, "note": "fixture"}


def main() -> int:
    FIX.mkdir(parents=True, exist_ok=True)

    gap = {"schema_version": "1.0.0", "base": BASE, "adapters": [
        _adapter("acc", "adapter:accounting", "stub"),
        _adapter("aud", "adapter:audit", "stub"),
        _adapter("fm", "adapter:finance", "stub"),
        _adapter("eco", "adapter:economics", "stub"),
        # tax 故意缺席
        _adapter("str", "adapter:strategy", "stub"),
    ]}
    (FIX / "manifest-gap.json").write_text(
        json.dumps(gap, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    ready = {"schema_version": "1.0.0", "base": BASE, "adapters": [
        _adapter(s, f"adapter:{n}", "ready" if s == "acc" else "stub")
        for s, n in (("acc", "accounting"), ("aud", "audit"), ("fm", "finance"),
                     ("eco", "economics"), ("tax", "taxation"), ("str", "strategy"))
    ]}
    (FIX / "manifest-ready.json").write_text(
        json.dumps(ready, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"[fixtures] {FIX/'manifest-gap.json'}")
    print(f"[fixtures] {FIX/'manifest-ready.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
