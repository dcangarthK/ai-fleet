#!/usr/bin/env bash
# The repo's full gate: what every pipeline build must pass. Used by the "fleet-gate" runner profile.
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m unittest tests/test_orchestrator_profile.py tests/test_grounding.py tests/test_ask_grounded.py tests/test_pipeline.py tests/test_policy.py tests/test_runner.py tests/test_runner_security.py \
  tests/test_runner_models.py tests/test_runner_policy.py tests/test_runner_power.py tests/test_evals.py \
  tests/test_runner_budget.py tests/test_runner_handoff.py tests/test_runner_live.py tests/test_runner_engines.py \
  tests/test_runner_stall.py tests/test_real_engine.py tests/test_onboard.py tests/test_runner_caps.py tests/test_runner_no_push.py tests/test_gateway.py tests/test_net_policy.py tests/test_runner_posture.py tests/test_windows_networking.py tests/test_runner_relay.py tests/test_opencode_audit_runner.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_controller.py tests/test_tasks_lineage.py tests/test_console.py tests/test_ask_grounded.py \
  tests/test_budget.py tests/test_tandem_audit_fixes_t2.py tests/test_continuation_source.py tests/test_cleanup_chain.py tests/test_limit_handoff.py tests/test_live.py tests/test_mcp_live.py tests/test_stall.py tests/test_dashboard_limits.py \
  tests/test_limit_reroute.py tests/test_admission_limit.py \
  tests/test_usage_watcher.py tests/test_capacity.py tests/test_networking_n2.py tests/test_relay_routing.py tests/test_cleanup_safety.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_slot_wait_and_times.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_opencode_audit_controller.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_leader.py tests/test_orchestrator_hygiene.py tests/test_briefs_reviewer.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_work_item_contract.py
python3 -m unittest tests/test_batch.py
python3 -m unittest tests/test_skills_repo.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_spawn_preflight.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_scenarios_controller.py
python3 -m unittest nodes/worker/test_quiet_bash_g2.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_task_start.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_resume_admission.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_gate_settle.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_review_record.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_merge_close.py
python3 -m unittest tests/test_pipeline_blocked.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_task_wiring.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_batch_mcp.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_completion_rules.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_dashboard_display.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_batch_routes.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_draft_routing.py tests/test_model_guard.py tests/test_intel.py tests/test_loop_heal.py tests/test_token_budget_h3.py tests/test_visible_decisions.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_scenarios_dashboard.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_ui_api.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_ui_states.py
python3 nodes/build.py --check
bash -n nodes/onboard.sh master/setup.sh
python3 -m unittest tests/test_iac_guard.py
python3 -m unittest tests/test_orchestrator_rules.py
python3 -m unittest tests/test_orchestrator_guard.py
python3 -m unittest tests/test_runner_gate_end.py
python3 -m unittest tests/test_runner_tools_denied.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_audit_t5_admission.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_audit_t5_mcp.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_mcp_trim.py tests/test_mcp_stale.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_disk_guard.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_controller_shutdown.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_controller_idle_cpu.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_db_integrity.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_leftover_worktrees.py
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_resume_parity_and_stale.py
python3 -m unittest tests/test_worker_bash_t4.py
# Console UI (docs/SPEC-ui-revamp.md 7): typecheck and unit tests.
( cd master/controller/ui && { [ -d node_modules ] || npm ci --prefer-offline --no-audit --no-fund; } && npm run -s typecheck && npx vitest run --reporter=dot )
echo "gate passed"
