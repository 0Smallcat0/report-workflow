"""Tests for the MCP server surface over the deterministic gates.

The payload functions are pure and importable without the optional ``mcp``
dependency; server construction itself is exercised only when the extra is
installed.
"""
import importlib
import importlib.util
import unittest

from report_workflow.profiles import PROFILE_IDS
from report_workflow.mcp_server import (
    list_profiles_payload,
    verify_claims_payload,
    workflow_status_payload,
)

def _mcp_available() -> bool:
    """Whether the module the server actually imports can be imported.

    Probing "mcp" alone found the top-level package on a runner where
    mcp.server.fastmcp does not exist, so the guard let the test through and it
    errored instead of skipping. Probe what is used, not what it starts with.
    mcp 2.x ships a stub mcp.server.fastmcp that raises on import, so
    find_spec alone reported it present; build_server falls back to the 2.x
    name, MCPServer, and the probe imports whichever the server would use.
    """
    for module, name in (("mcp.server.fastmcp", "FastMCP"), ("mcp.server.mcpserver", "MCPServer")):
        try:
            if getattr(importlib.import_module(module), name, None) is not None:
                return True
        except (ImportError, ModuleNotFoundError, ValueError):
            continue
    return False


MCP_AVAILABLE = _mcp_available()

EVIDENCE = [
    {
        "evidence_id": "ev_error",
        "content": "The error rate fell to 3.5% under the structured workflow, "
        "down from 9.0% for the manual baseline.",
        "evidence_type": "quantitative",
        "source_role": "primary_source",
        "evidence_grade": "high",
    },
]


def _claim(claim_id, text, evidence_ids, claim_type="factual", status="supported"):
    return {
        "claim_id": claim_id,
        "claim_text": text,
        "claim_type": claim_type,
        "status": status,
        "evidence_ids": evidence_ids,
    }


class VerifyClaimsPayloadTests(unittest.TestCase):
    def test_honest_claim_is_publishable(self):
        payload = verify_claims_payload(
            [_claim("c1", "The error rate fell to 3.5% under the structured workflow.", ["ev_error"])],
            EVIDENCE,
        )

        self.assertTrue(payload["publishable"])
        self.assertEqual(payload["verified_count"], 1)
        self.assertEqual(payload["blocked_count"], 0)

    def test_invented_statistic_is_blocked_by_deep_audit(self):
        payload = verify_claims_payload(
            [_claim("c1", "The error rate fell to 0.2% under the structured workflow.", ["ev_error"])],
            EVIDENCE,
        )

        self.assertFalse(payload["publishable"])
        blocked = payload["claim_results"][0]
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual(blocked["checker"], "FE")

    def test_fabricated_citation_is_blocked(self):
        payload = verify_claims_payload(
            [_claim("c1", "An external audit certified the results.", ["ev_ghost"])],
            EVIDENCE,
        )

        self.assertFalse(payload["publishable"])
        self.assertEqual(payload["claim_results"][0]["checker"], "FA")

    def test_sentences_are_synthesized_when_missing(self):
        # Without explicit sentences the claim must still be anchored, so FA
        # cannot fail with "claim does not appear in sentence_map".
        payload = verify_claims_payload(
            [_claim("c1", "The error rate fell to 3.5% under the structured workflow.", ["ev_error"])],
            EVIDENCE,
            sentences=None,
        )

        self.assertTrue(payload["publishable"])

    def test_wording_strength_flags_overclaiming(self):
        claim = _claim("c1", "The error rate fell to 3.5% under the structured workflow.", ["ev_error"])
        claim["wording_strength"] = "measured"
        evidence = [dict(EVIDENCE[0], evidence_grade="low")]

        payload = verify_claims_payload([claim], evidence)

        self.assertFalse(payload["publishable"])
        self.assertEqual(payload["wording_flags"][0]["checker"], "FD")

    def test_empty_inputs_are_rejected(self):
        with self.assertRaises(ValueError):
            verify_claims_payload([], EVIDENCE)
        with self.assertRaises(ValueError):
            verify_claims_payload([_claim("c1", "x", [])], [])


class ProfileAndStatusPayloadTests(unittest.TestCase):
    def test_profiles_payload_uses_report_profile_selector_only(self):
        payload = list_profiles_payload()

        self.assertEqual(payload["selector"], "report_profile")
        profile_ids = {profile["profile_id"] for profile in payload["profiles"]}
        self.assertIn("engineering_lab_report", profile_ids)
        self.assertIn("custom", profile_ids)
        self.assertEqual(len(profile_ids), len(PROFILE_IDS))

    def test_unknown_job_id_raises_value_error(self):
        with self.assertRaises(ValueError):
            workflow_status_payload("job_that_does_not_exist_anywhere")


class McpDependencyBoundTest(unittest.TestCase):
    """Runs even where the extra is absent, because that is the failing case.

    `mcp>=1.2` resolved to 2.0.0 in any clean environment, and 2.0 removed
    `mcp.server.fastmcp`, so `uvx --from "report-workflow[mcp]"
    report-workflow-mcp` -- the command the plugin and the README both give --
    exited before serving a single tool. Nothing here noticed: the development
    machine had 1.28.1 from an older install, and the tests below skip
    themselves when the import fails, so CI was green while the server was
    unusable. An upper bound is the fix; this test is what would have caught it.
    """

    def test_declared_extra_excludes_versions_without_fastmcp(self):
        import tomllib
        from pathlib import Path

        root = Path(__file__).resolve().parent.parent
        with open(root / "pyproject.toml", "rb") as handle:
            extras = tomllib.load(handle)["project"]["optional-dependencies"]
        spec = next(dep for dep in extras["mcp"] if dep.startswith("mcp"))
        self.assertIn(
            "<2",
            spec,
            "mcp 2.x removed mcp.server.fastmcp, which build_server imports",
        )


@unittest.skipUnless(MCP_AVAILABLE, "optional mcp extra not installed")
class ServerConstructionTests(unittest.TestCase):
    def test_build_server_exposes_the_whole_pipeline_not_just_the_gate(self):
        """MCP is the only surface every target agent speaks.

        The server used to expose three tools, none of which can produce a
        report, so an agent that installed it still had to clone this
        repository and copy the skill to get anywhere. The pipeline functions
        already existed in agent_wrapper; they were simply never registered.

        Each pipeline tool is checked against the function it delegates to, so
        renaming one in agent_wrapper fails here rather than at a caller's
        first invocation.
        """
        import asyncio

        from report_workflow import agent_wrapper
        from report_workflow.mcp_server import build_server

        server = build_server()
        tool_names = {tool.name for tool in asyncio.run(server.list_tools())}

        gate_tools = {"verify_claims", "list_report_profiles", "get_workflow_status"}
        pipeline_tools = {
            "check_environment": "check_setup",
            "start_report": "start_report_task",
            "get_next_action": "get_controlled_next_action",
            "submit_action": "submit_controlled_action",
            "query_evidence": "query_evidence",
            "lint_artifacts": "lint_agent_artifacts",
            # A statistic over the rows is what a report is written from, and
            # the ledger holds none: without this tool there is no id to cite
            # for a sample size or a median.
            "register_derived_evidence": "register_derived_evidence",
            "audit_engineering_report": "run_engineering_audit",
            "publish_report": "submit_and_publish_report",
            # Named by the task briefs and by the artifact linter's repair
            # hint, so it has to be callable from the surface those messages
            # are read on.
            "remap_agent_artifacts": "remap_agent_artifacts",
            "submit_revision_plan": "submit_revision_plan",
            "preview_revision_diff": "preview_revision_diff",
        }

        self.assertEqual(tool_names, gate_tools | set(pipeline_tools))
        for tool_name, wrapper_name in pipeline_tools.items():
            with self.subTest(tool=tool_name):
                self.assertTrue(
                    callable(getattr(agent_wrapper, wrapper_name, None)),
                    f"{tool_name} delegates to agent_wrapper.{wrapper_name}, which is gone",
                )


if __name__ == "__main__":
    unittest.main()
