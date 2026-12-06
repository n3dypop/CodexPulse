# Product Strategy Contract — n3dypop/CodexPulse

> Stored on the remote-only `autopilot-config` branch (`product.md`) and read by `repo-autopilot` Layer 5
> (`ux-friction`, `pm-ideation`, and `ai-prototype`).

---

## 1. One-Liner & Value Proposition

- **One-liner:** A self-hosted macOS Discord bot for monitoring Codex usage, forecasting limits,
- **Value proposition:** High leverage, low operational overhead, clear diagnostics, and fast time-to-first-value.

---

## 2. Target Users & Core Jobs-to-be-Done

| Persona | Context | Core Job-to-be-Done | Current Alternative |
|---|---|---|---|
| Primary user / solo developer | Daily workflow in n3dypop/CodexPulse | Complete core tasks quickly with clear feedback and zero manual toil | Ad-hoc scripts or manual checks |

---

## 3. Differentiators

- Simple, reliable architecture with minimal moving parts and clear failure diagnostics.
- Fast local and CI feedback loops without paid external infrastructure dependencies.

---

## 4. Current Stage & Monetization Model

```autopilot
stage: pre-pmf
monetization: none
```

- **Revenue / cost constraint:** Keep recurring infrastructure cost at $0 (solo-developer friendly).

---

## 5. Current #1 Bottleneck & North Star Metric

```autopilot
bottleneck: activation
north_star_metric: Weekly active completed workflows with zero unhandled user-facing errors
focus_areas:
  - "First-run onboarding clarity, actionable error messages, and self-service diagnostics"
  - "Surface high-value insights from data/state the project already computes or stores"
```

---

## 6. Strict Non-Goals (NEVER Propose or Prototype)

> Layer 5 AI MUST treat every bullet below as a **hard exclusion**. Proposals or prototypes that touch
> any of these are rejected automatically.

- Never introduce paid SaaS dependencies, external telemetry SDKs, or recurring cloud infrastructure costs.
- Never weaken authentication, secret handling, or permission boundaries.
- Never add multi-tenant billing, account management, or heavy background daemons unless explicitly requested.

---

## 7. User Feedback & Competitor Notes

- Prioritize small, self-contained improvements (`xs`–`m` effort) that eliminate user friction or leverage existing state.

---

## 8. `ai-prototype` Acceptance Criteria & Feature Flag Convention

```autopilot
feature_flag_default: off
feature_flag_pattern: NONE
feature_flag_mechanism: none
```

- Flagless MVP mode (`feature_flag_mechanism: none`): keep diffs small, additive, backward-compatible, and directly verified by automated tests.
