import json
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest
import zipfile


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "post-slack-channel-message.yml"
HEAD = "a" * 40
VALID_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

GH_SHIM = r'''
import json
import os
from pathlib import Path
import subprocess
import sys

root = Path(os.environ["FIXTURES"])
data = json.loads((root / "fixture.json").read_text())
args = sys.argv[1:]
endpoint = next(arg for arg in args if arg == "user" or arg.startswith("repos/"))

if endpoint == "user":
    value = {"login": data.get("login", "ecoscope-elebot")}
elif endpoint.endswith("/runs/100/attempts/1"):
    value = data["run"]
elif endpoint.endswith("/runs/100"):
    value = {"run_attempt": data.get("latest_attempt", 1)}
elif endpoint.endswith("/attempts/1/jobs?per_page=100"):
    value = [{"jobs": [{"steps": [{"name": data["upload_step"], "conclusion": data.get("upload_conclusion", "success")}]}]}]
elif endpoint.endswith("/artifacts?per_page=100"):
    value = [{"artifacts": data.get("artifacts", [data["artifact"]])}]
elif endpoint.endswith("/artifacts/200/zip"):
    sys.stdout.buffer.write((root / "artifact.zip").read_bytes())
    sys.exit(0)
else:
    sys.exit("Unexpected gh request: " + endpoint)

output = json.dumps(value)
if "--jq" in args:
    filtered = subprocess.run(
        ["jq", "-r", args[args.index("--jq") + 1]],
        input=output, text=True, capture_output=True, check=True,
    )
    output = filtered.stdout
print(output, end="")
'''

CURL_SHIM = r'''
import json
import os
from pathlib import Path
import sys

root = Path(os.environ["FIXTURES"])
data = json.loads((root / "fixture.json").read_text())
args = sys.argv[1:]
url = args[-1]
out_path = Path(args[args.index("--output") + 1])

record = {"url": url}
if "--data-binary" in args:
    raw = args[args.index("--data-binary") + 1]
    if raw.startswith("@"):
        record["bytes"] = Path(raw[1:]).stat().st_size
    else:
        record["body"] = json.loads(raw)

with (root / "curl_calls.jsonl").open("a") as log:
    log.write(json.dumps(record) + "\n")

if url.endswith("/files.getUploadURLExternal"):
    resp = data.get("upload_url_response", {"ok": True, "upload_url": "https://files.slack.com/upload/v1/abc", "file_id": "F12345"})
    out_path.write_text(json.dumps(resp))
    print(data.get("upload_url_status", "200"), end="")
elif url.startswith("https://files.slack.com/upload/"):
    out_path.write_text("OK")
    print(data.get("binary_upload_status", "200"), end="")
elif url.endswith("/files.completeUploadExternal"):
    resp = data.get("complete_response", {"ok": True, "files": [{"id": "F12345"}]})
    out_path.write_text(json.dumps(resp))
    print(data.get("complete_status", "200"), end="")
elif url.endswith("/chat.postMessage"):
    resp = data.get("post_response", {"ok": True, "channel": "C01234567", "ts": "100.000001"})
    out_path.write_text(json.dumps(resp))
    print(data.get("post_status", "200"), end="")
else:
    sys.exit("Unexpected curl url: " + url)
'''


def extract_run_script() -> str:
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "run: |") + 1
    return textwrap.dedent("\n".join(lines[start:])) + "\n"


def make_fixture() -> dict:
    return {
        "run": {
            "repository": {"full_name": "wildlife-dynamics/compose"},
            "head_repository": {"full_name": "wildlife-dynamics/compose"},
            "path": ".github/workflows/ga4-weekly-metrics.yml",
            "run_attempt": 1,
            "event": "workflow_dispatch",
            "head_sha": HEAD,
        },
        "upload_step": "Save Slack message (ga4-weekly-metrics)",
        "artifact": {
            "id": 200,
            "name": "slack-message-1-ga4-weekly-metrics",
            "expired": False,
            "size_in_bytes": 512,
            "workflow_run": {"id": 100, "head_sha": HEAD},
        },
        "envelope": {
            "version": 1,
            "repository": "wildlife-dynamics/compose",
            "source_run_id": "100",
            "source_run_attempt": "1",
            "report_key": "ga4-weekly-metrics",
            "text": "Ecoscope Web — MAU (28d): 411",
            "blocks": [
                {"type": "header", "text": {"type": "plain_text", "text": "Ecoscope Web"}},
                {"type": "context", "elements": [{"type": "mrkdwn", "text": "Footer"}]},
            ],
            "attachment": {
                "filename": "chart.png",
                "title": "12-Week Active Users Trend",
                "alt_text": "12-week MAU and WAU chart",
            },
        },
    }


class PostSlackChannelMessageWorkflowTest(unittest.TestCase):
    def run_workflow(self, fixture: dict, chart_bytes: bytes | None = VALID_PNG, env_overrides: dict | None = None):
        script = extract_run_script()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            for name, body in (("gh", GH_SHIM), ("curl", CURL_SHIM)):
                shim = bin_dir / name
                shim.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
                shim.chmod(0o755)

            (root / "fixture.json").write_text(json.dumps(fixture), encoding="utf-8")
            with zipfile.ZipFile(root / "artifact.zip", "w") as zf:
                zf.writestr("message.json", json.dumps(fixture["envelope"]))
                if chart_bytes is not None:
                    zf.writestr("chart.png", chart_bytes)

            env = os.environ.copy()
            env.update({
                "PATH": f"{bin_dir}:{env['PATH']}",
                "FIXTURES": str(root),
                "GITHUB_REPOSITORY": "wildlife-dynamics/.github",
                "GITHUB_EVENT_NAME": "workflow_dispatch",
                "GITHUB_REF": "refs/heads/main",
                "GH_TOKEN": "fake-gh-token",
                "SLACK_BOT_TOKEN": "xoxb-fake-token",
                "CHANNEL_KEY": "ecoscope",
                "SLACK_NOTIFICATION_CHANNEL_ID_MAP": json.dumps({
                    "ecoscope": "C01234567",
                    "ecoscope-devs": "C0DEVS123",
                    "ecoscope-slackbot-testing": "C0TEST999",
                }),
                "SOURCE_REPO": "wildlife-dynamics/compose",
                "SOURCE_RUN_ID": "100",
                "SOURCE_RUN_ATTEMPT": "1",
                "REPORT_KEY": "ga4-weekly-metrics",
            })
            if env_overrides:
                env.update(env_overrides)

            result = subprocess.run(["bash", "-c", script], env=env, text=True, capture_output=True)
            calls_file = root / "curl_calls.jsonl"
            calls = [json.loads(line) for line in calls_file.read_text().splitlines()] if calls_file.exists() else []
            return result, calls

    def test_delivers_message_with_embedded_chart(self):
        result, calls = self.run_workflow(make_fixture())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 4)
        post_body = calls[3]["body"]
        self.assertEqual(post_body["channel"], "C01234567")
        self.assertFalse(post_body["unfurl_links"])
        self.assertEqual(len(post_body["blocks"]), 3)
        self.assertEqual(post_body["blocks"][1]["type"], "image")
        self.assertEqual(post_body["blocks"][1]["slack_file"], {"id": "F12345"})
        self.assertEqual(post_body["blocks"][2]["type"], "context")

    def test_delivers_text_only_message_without_attachment(self):
        fx = make_fixture()
        fx["envelope"]["attachment"] = None
        result, calls = self.run_workflow(fx, chart_bytes=None)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0]["url"].endswith("/chat.postMessage"))
        self.assertEqual(len(calls[0]["body"]["blocks"]), 2)

    def test_rejects_missing_png_when_attachment_declared(self):
        result, calls = self.run_workflow(make_fixture(), chart_bytes=None)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, [])

    def test_rejects_invalid_png_magic_bytes(self):
        result, calls = self.run_workflow(make_fixture(), chart_bytes=b"not-a-png-file")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, [])

    def test_delivers_for_push_event_from_trusted_producer(self):
        fx = make_fixture()
        fx["run"]["event"] = "push"
        result, calls = self.run_workflow(fx)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 4)

    def test_rejects_untrusted_producer_workflow(self):
        fx = make_fixture()
        fx["run"]["path"] = ".github/workflows/untrusted.yml"
        result, calls = self.run_workflow(fx)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, [])

    def test_rejects_missing_slack_scope_error(self):
        fx = make_fixture()
        fx["upload_url_response"] = {"ok": False, "error": "missing_scope", "needed": "files:write"}
        result, calls = self.run_workflow(fx)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing_scope", result.stderr)
        self.assertEqual(len(calls), 1)

    def test_routes_to_selected_channel_key(self):
        fx = make_fixture()
        fx["envelope"]["attachment"] = None
        result, calls = self.run_workflow(
            fx,
            chart_bytes=None,
            env_overrides={"CHANNEL_KEY": "ecoscope-slackbot-testing"},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["body"]["channel"], "C0TEST999")

        result_devs, calls_devs = self.run_workflow(
            fx,
            chart_bytes=None,
            env_overrides={"CHANNEL_KEY": "ecoscope-devs"},
        )
        self.assertEqual(result_devs.returncode, 0, result_devs.stderr)
        self.assertEqual(calls_devs[0]["body"]["channel"], "C0DEVS123")

    def test_rejects_unknown_channel_key(self):
        result, calls = self.run_workflow(
            make_fixture(),
            env_overrides={"CHANNEL_KEY": "random-channel"},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unknown channel_key", result.stderr)
        self.assertEqual(calls, [])

    def test_delivers_weekly_recap_with_thread_replies(self):
        fx = make_fixture()
        fx["run"]["path"] = ".github/workflows/weekly-recap.yml"
        fx["upload_step"] = "Save Slack message (weekly-recap)"
        fx["artifact"]["name"] = "slack-message-1-weekly-recap"
        fx["envelope"]["report_key"] = "weekly-recap"
        fx["envelope"]["thread_replies"] = [
            {
                "text": "Shipped features details",
                "blocks": [
                    {"type": "section", "text": {"type": "mrkdwn", "text": "*Features (1)*\n• <#1>"}}
                ],
            }
        ]
        result, calls = self.run_workflow(
            fx,
            env_overrides={"REPORT_KEY": "weekly-recap", "CHANNEL_KEY": "ecoscope-slackbot-testing"},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 5)
        main_post = calls[3]["body"]
        thread_post = calls[4]["body"]
        self.assertEqual(main_post["channel"], "C0TEST999")
        self.assertEqual(thread_post["channel"], "C0TEST999")
        self.assertEqual(thread_post["thread_ts"], "100.000001")
        self.assertEqual(thread_post["text"], "Shipped features details")

    def test_delivers_unshipped_main_summary_with_multiple_thread_replies(self):
        fx = make_fixture()
        fx["run"]["path"] = ".github/workflows/unshipped-main-summary.yml"
        fx["upload_step"] = "Save Slack message (unshipped-main-summary)"
        fx["artifact"]["name"] = "slack-message-1-unshipped-main-summary"
        fx["envelope"]["report_key"] = "unshipped-main-summary"
        fx["envelope"]["attachment"] = None
        fx["envelope"]["thread_replies"] = [
            {
                "text": f"Repo {i}",
                "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": f"*repo-{i}* (1 commit)"}}],
            }
            for i in range(15)
        ]
        result, calls = self.run_workflow(
            fx,
            chart_bytes=None,
            env_overrides={"REPORT_KEY": "unshipped-main-summary", "CHANNEL_KEY": "ecoscope-devs"},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 16)
        self.assertEqual(calls[0]["body"]["channel"], "C0DEVS123")
        self.assertEqual(calls[15]["body"]["thread_ts"], "100.000001")
        self.assertEqual(calls[15]["body"]["text"], "Repo 14")

    def test_rejects_malformed_thread_reply(self):
        fx = make_fixture()
        fx["envelope"]["attachment"] = None
        fx["envelope"]["thread_replies"] = [{"text": "", "blocks": []}]
        result, calls = self.run_workflow(fx, chart_bytes=None)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
