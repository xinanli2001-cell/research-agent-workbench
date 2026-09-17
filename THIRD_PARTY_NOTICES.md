# UI source attribution

## Eigent

Repository: https://github.com/eigent-ai/eigent
Pinned upstream revision: `6bb55842f73766f7b219aa5ef5bcf5965f3acdaa`
License: Apache License, Version 2.0.
Upstream copyright: Copyright 2025-2026 @ Eigent.ai All Rights Reserved (SidebarShell); Copyright 2026 @ Eigent.AI (LICENSE).

Code reused and modified on 2026-09-14:

- `src/components/Layout/AppSidebar/SidebarShell.tsx` → `frontend/src/vendor/eigent/SidebarShell.tsx`: retain the composable aside/inner structure and props; replace Tailwind/cn dependencies with local CSS, omit unused section helpers. Upstream header retained.
- `src/style/token.css` → `frontend/src/vendor/eigent/tokens.css`: select neutral color values, prefix names to avoid collisions. Other palettes and shadows are omitted.

Full upstream license is included at `frontend/public/licenses/eigent.txt` and served at `/licenses/eigent.txt`. The upstream root `NOTICE` URL returned HTTP 404 at this revision; no upstream root NOTICE was available to carry over. This document records local attribution and changes.

Other research workflow code and UI composition are local adaptations. No upstream runtime, Electron bridge, auth, tracking, cloud endpoint, logo or branding has been imported.

## Visual references (no source code copied)

- Tencent WorkBuddy official task-bar screenshots and task/result navigation: https://www.workbuddy.cn/docs/workbuddy/From-Beginner-to-Expert-Guide/Function-Description/Task-Bar
- AionUi: https://github.com/iOfficeAI/AionUi

The local product is named 科研搭子. No affiliation or endorsement by Tencent, Eigent or AionUi is claimed.

## Research-agent design references (no source code copied)

The 2026-09-15 research capabilities reimplement ideas described by these projects; no source files were imported. See `docs/implementation/abstract-alignment.md`.

- Agent Laboratory (MIT): https://github.com/SamuelSchmidgall/AgentLaboratory — staged workflow, code-writing solver, copilot mode.
- The AI Scientist v2 (The AI Scientist Source Code License): https://github.com/sakanaai/ai-scientist-v2 — bounded debug depth, reviewer rubric, sandboxing guidance. Its license terms were not applied because no code was used.
- PaperQA2 (Apache-2.0): https://github.com/Future-House/paper-qa — retrieval with contextual scored summaries and multi-provider metadata.
- paper-search-mcp (MIT): https://github.com/openags/paper-search-mcp — multi-source academic search.
- DeepAnalyze (MIT): https://github.com/ruc-datalab/DeepAnalyze — analyze/code/execute loop.
- FAROS: https://github.com/OpenNSWM-Lab/FAROS — typed plan contract, research memory, claim–evidence–measurement audit.
- Open Science Desktop (MIT): https://github.com/ai4s-research/open-science — local-first provenance and approval of execution.
- ARIS / Auto-Research-In-Sleep (MIT): https://github.com/wanshuiyin/Auto-claude-code-research-in-sleep and arXiv:2605.03042 — cross-model executor/reviewer split, experiment-audit dimensions, result-to-claim gate with fail-closed rules, assumption ledger. Reimplemented in `server/assurance.py`; no SKILL.md or tool files were copied.
- "Why LLMs Aren't Scientists Yet: Lessons from Four Autonomous Research Attempts" (arXiv:2601.03315) — failure-mode taxonomy used for evaluation signals.

Literature metadata providers (Crossref, arXiv, OpenAlex, Semantic Scholar, NCBI E-utilities/PubMed) are queried at run time under their own terms of use.
