# product_qa_agent (UC2)

Product-knowledge Q&A agent on **Claude Sonnet 5**, built with Strands.

**Cost attribution:** per-**agent**/per-**model** via its own tagged application inference
profile `aim3311-product-qa-sonnet5` (tags `agent=product_qa_agent`, `model=claude-sonnet-5`,
`tier=frontier`); per-**user** via the federated session the runtime client passes in.

Run: `uv run agents/clients/invoke_qa.py --user alice --prompt "<question>"`
