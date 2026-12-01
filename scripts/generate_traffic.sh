#!/usr/bin/env bash
#
# Generate sustained, attributed traffic against the DEPLOYED agents:
#   - sre_agent   on AgentCore Runtime  (via the SRE invoker, default agents/clients/invoke_sre.py)
#   - product_qa  on EKS Fargate         (via the QA  invoker, default agents/clients/invoke_qa.py;
#                                          reached through a kubectl port-forward this script manages)
#   - summarizer  on Lambda              (via the summarizer invoker, default agents/clients/invoke_summarizer.py)
#
# Each iteration invokes ALL agents (default 100 iterations each), alternating the two
# federated users, with a fixed pause between every invocation (default 10s). Each agent runs
# inside its own Bedrock project, so the traffic splits per project.
#
#   scripts/generate_traffic.sh                 # 100x each, 10s apart, default invokers
#   scripts/generate_traffic.sh 20 5            # 20x each, 5s apart
#   SRE_INVOKER=agents/clients/invoke_sre.py QA_INVOKER=agents/clients/invoke_qa.py scripts/generate_traffic.sh
#   ITERATIONS=50 SLEEP=10 scripts/generate_traffic.sh
#
# The invoker script paths are parameters (env overrides below) so you can point at other
# invokers without editing this script.
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1

export AWS_PROFILE="${AWS_PROFILE:-yiwenzhg+demo_marketing_dept_account-admin}"
# Resolved IDs/ARNs come from infra/cdk-outputs.json (read by shared/config.py) -- no .env.

ITERATIONS="${1:-${ITERATIONS:-100}}"
SLEEP="${2:-${SLEEP:-10}}"

# Invoker scripts (parameters). Set one to empty to skip that agent, e.g.
#   QA_INVOKER="" scripts/generate_traffic.sh      # skip product_qa
#   SUM_INVOKER="" scripts/generate_traffic.sh     # skip the summarizer (it also runs hourly)
SRE_INVOKER="${SRE_INVOKER-agents/clients/invoke_sre.py}"
QA_INVOKER="${QA_INVOKER-agents/clients/invoke_qa.py}"
SUM_INVOKER="${SUM_INVOKER-agents/clients/invoke_summarizer.py}"

USERS=(alice bob)
# Mixed prompts so the supervisor (Claude Sonnet 5) routes to BOTH sub-agents:
#   * routine/quick checks  -> nova_triage   (Nova 2 Lite, efficient)
#   * hard root-cause asks   -> kimi_deep_dive (Kimi K2.5)
# Interleaved so consecutive iterations alternate routes and all 3 models get traffic.
SRE_PROMPTS=(
  # routine -> nova_triage
  "Quick check: first step when a latency alarm fires on the web tier?"
  # deep root-cause -> kimi_deep_dive
  "Do a deep root-cause analysis: intermittent 500s spike every ~6 hours, correlated with rising GC pause times and DB connection-pool exhaustion across three services. Reason through the most likely root cause."
  # routine -> nova_triage
  "Routine lookup: how do I check error rates for the last 15 minutes?"
  # deep root-cause -> kimi_deep_dive
  "Root-cause this carefully: p99 latency tripled right after a deploy, CPU stays flat, but thread counts climb steadily until the pods OOM. Walk through the probable failure mode."
  # routine -> nova_triage
  "Quick: first runbook steps for a CPU alarm on the web tier?"
  # deep root-cause -> kimi_deep_dive
  "Analyze deeply: cascading timeouts between service A -> B -> C started after a config change, yet A's own error rate is unchanged. Trace the most probable root cause with justification."
  # routine -> nova_triage
  "Quick: safe way to roll back a bad deploy?"
  # deep root-cause -> kimi_deep_dive
  "Hard problem: request latency and cache-miss rate rose together after scaling out the fleet. Reason about the correlations and identify the single most probable root cause."
)
QA_PROMPTS=(
  "In one sentence, what is an application inference profile?"
  "One sentence: how do session tags help cost tracking?"
  "Briefly: difference between Starter and Pro plans?"
  "One line: does the Pro plan include SSO?"
)

legs=0
[ -n "$SRE_INVOKER" ] && legs=$((legs + 1))
[ -n "$QA_INVOKER" ]  && legs=$((legs + 1))
[ -n "$SUM_INVOKER" ] && legs=$((legs + 1))
if (( legs == 0 )); then echo "All invokers empty -- nothing to do."; exit 1; fi

LOG="/tmp/aim3311_traffic_$(date +%Y%m%d_%H%M%S).log"
total=$((ITERATIONS * legs))
echo "Profile      : $AWS_PROFILE"
echo "SRE invoker  : $SRE_INVOKER  (sre_agent @ AgentCore)"
echo "QA  invoker  : $QA_INVOKER  (product_qa @ EKS)"
echo "SUM invoker  : $SUM_INVOKER  (llm-summarizer @ Lambda)"
echo "Iterations   : $ITERATIONS  (=> $total total invocations)"
echo "Pause        : ${SLEEP}s between every invocation"
echo "Detail log   : $LOG"
echo "Est. runtime : ~$(( total * SLEEP / 60 )) min"
echo "--------------------------------------------------------------"

# product_qa has no load balancer: keep a kubectl port-forward to its Service on 127.0.0.1
# (loopback only) for the whole run, restarting it if it drops (e.g. the pod restarted).
QA_CLUSTER="aim3311-qa"; QA_PORT=8080; PF_PID=""
ensure_port_forward() {
  if [ -n "$PF_PID" ] && kill -0 "$PF_PID" 2>/dev/null && nc -z 127.0.0.1 "$QA_PORT" 2>/dev/null; then
    return 0
  fi
  [ -n "$PF_PID" ] && kill "$PF_PID" 2>/dev/null
  kubectl config get-contexts "$QA_CLUSTER" >/dev/null 2>&1 \
    || aws eks update-kubeconfig --name "$QA_CLUSTER" --alias "$QA_CLUSTER" >>"$LOG" 2>&1
  kubectl --context "$QA_CLUSTER" port-forward svc/product-qa "$QA_PORT:80" >>"$LOG" 2>&1 &
  PF_PID=$!
  for _ in $(seq 1 30); do nc -z 127.0.0.1 "$QA_PORT" 2>/dev/null && return 0; sleep 1; done
  echo "port-forward to $QA_CLUSTER failed (see $LOG)"; return 1
}
trap '[ -n "$PF_PID" ] && kill "$PF_PID" 2>/dev/null' EXIT

ok=0; fail=0; n=0
call() {  # <label> <user-label> <invoker> [invoker args...]
  local label="$1" who="$2"; shift 2
  n=$((n + 1))
  local ts; ts="$(date +%H:%M:%S)"
  if uv run "$@" >>"$LOG" 2>&1; then
    ok=$((ok + 1)); local status="ok"
  else
    fail=$((fail + 1)); local status="FAIL (see log)"
  fi
  printf "[%s] %3d/%3d  %-16s user=%-5s %s\n" "$ts" "$n" "$total" "$label" "$who" "$status"
  if (( n < total )); then sleep "$SLEEP"; fi
}

for ((i = 1; i <= ITERATIONS; i++)); do
  user="${USERS[$(( (i - 1) % ${#USERS[@]} ))]}"
  sre_p="${SRE_PROMPTS[$(( (i - 1) % ${#SRE_PROMPTS[@]} ))]}"
  qa_p="${QA_PROMPTS[$(( (i - 1) % ${#QA_PROMPTS[@]} ))]}"
  # QA is mostly alice, but bob makes a few calls too (every 4th iteration)
  # so product_qa cost attributes across both federated users.
  qa_user="alice"
  (( i % 4 == 0 )) && qa_user="bob"
  [ -n "$SRE_INVOKER" ] && call "sre/agentcore"    "$user"    "$SRE_INVOKER" --user "$user"    --prompt "$sre_p"
  [ -n "$QA_INVOKER" ]  && ensure_port_forward \
                        && call "qa/eks"           "$qa_user" "$QA_INVOKER"  --user "$qa_user" --prompt "$qa_p" \
                          --url "http://127.0.0.1:$QA_PORT"
  [ -n "$SUM_INVOKER" ] && call "summarizer/lambda" "-"       "$SUM_INVOKER"
done

echo "--------------------------------------------------------------"
echo "Done. ok=$ok fail=$fail total=$total"
echo "See per-user/agent/model dollars:  uv run python analysis/run_analysis.py --live"
