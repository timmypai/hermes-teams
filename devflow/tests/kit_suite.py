"""Partition discovery: every test runs exactly once, in its required environment."""
import argparse
from pathlib import Path
import sys
import unittest


# These checks use real local tools; separate cases with remote/dispatcher fixtures.
LOCAL = {
    "test_check.TemplatePytest",
    "test_check.TemplateNativeTests",
    "test_kanban_writes.UnavailableWriter",
    "test_goal_mode.Plan.test_plan_cards_reads_full_hermes_sqlite_without_calling_kanban_show",
    "test_goal_mode.Plan.test_absent_or_incomplete_board_does_not_invoke_cli",
    "test_pr_a.DocAndContractConsistency.test_approval_requires_registered_nonroot_os_identity",
    "test_p0_p10.PreflightCli",
    "test_pr_b.TickKeyAndPreflightLocalScenarios",
    "test_pr_b.ReviewRoundBreakerWatermark.test_watermark_resets_on_completed_adj_and_human_unblock_but_not_transient_and_blocks_preflight",
    "test_pr_d.PrSubmit.test_standalone_taskless_preflight_still_works",
}
NATIVE = {
    "test_kanban_writes.NativeWriter",
    "test_goal_mode.Plan.test_repair_bodies_enables_goal_mode_in_place_for_pending_dev_ops",
    "test_pipeline.BinDevflowPipelineIntegration.test_stop_after_holds_ready_epic_gates_final_acceptance_and_blocks_worker_spoofing",
    "test_autonomy_hardening.ImmutableVerbatimUserDecisionsTests",
    "test_onboarding_block_binding.NativePlanRiskAndRecurrenceTests",
}
LOCAL_REGRESSIONS = {
    "test_pipeline.BinDevflowPipelineIntegration.test_start_at_before_start_and_runtime_stop_gates",
    "test_pipeline.BinDevflowPipelineIntegration.test_stop_after_implement_checkpoint_pause_advance_and_resume_to_pr_submit",
    "test_pr_d.PrSubmit.test_dry_run_stops_after_a_green_preflight",
    "test_pr_d.PrSubmit.test_green_preflight_pushes_opens_the_pr_and_binds_the_card",
    "test_pr_d.PrSubmit.test_repeated_submit_updates_pr_metadata_with_gh_pr_edit_and_verifies",
}
PARTITIONS = {
    "local": LOCAL,
    "local-regressions": LOCAL_REGRESSIONS,
    "native": NATIVE,
    "regressions": set(),
}


def cases(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from cases(item)
        else:
            yield item


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group", choices=PARTITIONS)
    group = parser.parse_args().group
    loader = unittest.TestLoader()
    discovered = loader.discover(str(Path(__file__).resolve().parent))
    if loader.errors:
        sys.exit("\n".join(loader.errors))
    selected = unittest.TestSuite()
    found = set()
    for test in cases(discovered):
        name = test.id()
        keys = (name, name.rsplit(".", 1)[0])
        matches = {partition: matched for partition, names in PARTITIONS.items()
                   if (matched := names.intersection(keys))}
        if len(matches) > 1:
            sys.exit(f"Test selected by multiple partitions: {name} ({', '.join(matches)})")
        partition = next(iter(matches), "regressions")
        found.update(matches.get(partition, ()))
        if group == partition:
            selected.addTest(test)
    if missing := set().union(*PARTITIONS.values()) - found:
        sys.exit(f"Required checks missing from discovery: {sorted(missing)}")
    if not selected.countTestCases():
        sys.exit(f"No tests selected for {group}")
    result = unittest.TextTestRunner(verbosity=2).run(selected)
    sys.exit(not result.wasSuccessful())
