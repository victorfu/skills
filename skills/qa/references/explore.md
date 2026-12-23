# Choosing cases

Start with a visible promise or supplied requirement. Pair a normal path with the most consequential way it could fail. For search, verify matching rows, a no-match state and recovery after clearing filters. For a permitted preference change, compare the old value, acknowledgement and value after reload.

Where relevant try boundary inputs, validation and error recovery, back navigation, empty states, narrow viewports and keyboard focus or activation. Record viewport and conditions. These checks cannot certify WCAG compliance or performance.

Classify by observable symptom such as functional, navigation, persistence, content, layout, responsiveness or keyboard access. Keep UX suggestions separate. Explain severity with affected users, consequence and available workaround, independently of verification.

| Severity | Impact |
| --- | --- |
| critical | Data loss or a blocked essential journey with no safe alternative |
| high | Major capability unavailable to affected users without a reasonable workaround |
| medium | Significant disruption with a practical recovery path |
| low | Localized defect with little task impact |

Design sources include Vercel Labs' [Dogfood workflow](https://github.com/vercel-labs/agent-browser/blob/4afc37cda839e2b6c6811c8967cfea98e8193492/skill-data/dogfood/SKILL.md), [taxonomy](https://github.com/vercel-labs/agent-browser/blob/4afc37cda839e2b6c6811c8967cfea98e8193492/skill-data/dogfood/references/issue-taxonomy.md) and [report](https://github.com/vercel-labs/agent-browser/blob/4afc37cda839e2b6c6811c8967cfea98e8193492/skill-data/dogfood/templates/dogfood-report-template.md) for exploration and evidence organization, and [Microsoft Playwright CLI](https://github.com/microsoft/playwright-cli/tree/e21cc1fbaaff0f57dedc4e1a07f174978f729403) for session operations. No upstream workflow needs to be loaded at runtime.
