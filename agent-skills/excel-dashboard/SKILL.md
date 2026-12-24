---
name: excel-dashboard
description: Interview the owner about their data file, then draft a Tableau-style Excel dashboard spec (KPI cards, slicers, charts, drill-down) and generate build code that turns their data file into an interactive Excel dashboard, plus optional Tableau extracts (CSV / .hyper) and connection instructions.
disable-model-invocation: true
---

<!-- From the AI Product Development Toolkit (https://github.com/TechNomadCode/AI-Product-Development-Toolkit). Paste its skills install line again to update. -->

Run the prompt in `excel-dashboard.md` in this skill's folder. If the file is missing, tell the owner to install the skills again.

- Read it in full and follow it exactly, as if the owner had pasted it.
- Fill its placeholders from the owner: use what's in their message or the files they point to, and ask for the rest. Don't guess.
- When the owner approves the draft spec and build code, offer to save them as files (dashboard-spec.md, build_dashboard.py, RUN_IN_EXCEL.md, and optionally TABLEAU_CONNECT.md plus a Tableau CSV/hyper extract). The spec should cover KPI cards, slicers/timelines, charts, calculated parameters, drill-down links, layout, and Tableau connection choices.