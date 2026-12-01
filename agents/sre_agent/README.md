# sre_agent (UC2)

Site-reliability **supervisor** built with Strands, spanning **three models** to demonstrate
per-agent cost tracking across models:
- **supervisor** → Claude Sonnet 5 (frontier) — plans and delegates
- **nova_triage** sub-agent → Nova 2 Lite (efficient)
- **kimi_deep_dive** sub-agent → Kimi K2.5 (in-region, on-demand)

**Cost attribution:** all three models run under the **one SRE federated role**
(`aim3311-sre-federated-role`), assumed per user → every call attributes **per-user and
per-agent** in CUR `line_item_iam_principal`, regardless of model. `requestMetadata.agent=sre_agent`
rolls the cost up to the agent; `requestMetadata.model` splits it per model. No application
inference profile — the role is scoped to the three system inference profiles.

Run: `uv run agents/clients/invoke_sre.py --user bob --prompt "<question>"`
