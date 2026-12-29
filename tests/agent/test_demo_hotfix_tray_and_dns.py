"""Targeted Final Demo Hotfix agent tests: BUG-01 (DNS runtime unblock) and BUG-02 (Tk multi-file task isolation)."""
import base64
import tempfile
import tkinter as tk
import unittest
from pathlib import Path

from agent.ogk_agent.dns.runtime import DnsRuntime, DnsSettings
from agent.ogk_agent.tray.w6_optional_ui import open_reward_sheet

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"UNITTEST-PNG-"
JPG_BYTES = b"\xff\xd8\xff\xe0" + b"UNITTEST-JPG-"
PDF_BYTES = b"%PDF-1.4\n%%EOF\n"


class DemoHotfixAgentTests(unittest.TestCase):
    def test_bug01_dns_runtime_unblock_clears_notice_and_cooldown(self):
        rt = DnsRuntime(DnsSettings(enabled=False))
        rt.set_policy(
            {
                "whitelist": [],
                "blacklist": [{"domain": "youtube.com", "rule_id": "r-yt", "set_by": "parent:1"}],
                "safesearch": True,
            },
            version=1,
            policy_id="p1",
        )
        action, _ = rt._decide("youtube.com")
        self.assertEqual(action, "block")
        self.assertIsNotNone(rt.status()["last_event"])
        self.assertIn("youtube.com", rt._blocked_at)

        # Parent approves unblock_mistake -> blacklist entry removed in policy v2
        rt.set_policy({"whitelist": [], "blacklist": [], "safesearch": True}, version=2, policy_id="p1")
        self.assertIsNone(rt.status()["last_event"])
        self.assertNotIn("youtube.com", rt._blocked_at)
        action2, _ = rt._decide("youtube.com")
        self.assertEqual(action2, "allow")

    def test_bug02_tk_same_title_tasks_isolated_5_files_and_reject_6th(self):
        submitted: list[tuple[str, list[dict] | None]] = []

        def on_notify(task_id, payload=None):
            submitted.append((task_id, payload))
            return True

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            files = []
            for i in range(6):
                p = d / f"math_{i+1}.png"
                p.write_bytes(PNG_BYTES + str(i).encode("ascii"))
                files.append(str(p))
            p_other = d / "task2_proof.pdf"
            p_other.write_bytes(PDF_BYTES)

            root = tk.Tk()
            root.withdraw()
            try:
                t1 = "11111111111111111111111111111111"
                t2 = "22222222222222222222222222222222"
                state = {
                    "server_connected": True,
                    "reward_tasks": [
                        {"id": t1, "title": "Hoàn thành bài tập toán", "reward_min": 15, "status": "pending"},
                        {"id": t2, "title": "Hoàn thành bài tập toán", "reward_min": 15, "status": "pending"},
                    ],
                }
                win = open_reward_sheet(root, state, on_notify=on_notify)
                root.update_idletasks()

                # Add 5 files to task #1
                added1, err1 = win._add_files_for_task(t1, files[:5], show_dialogs=False)
                self.assertEqual(added1, 5)
                self.assertIsNone(err1)
                # Add 1 distinct file to task #2
                added2, err2 = win._add_files_for_task(t2, [str(p_other)], show_dialogs=False)
                self.assertEqual(added2, 1)
                self.assertIsNone(err2)

                # Confirm strict isolation
                self.assertEqual(len(win._selected_by_task_id[t1]), 5)
                self.assertEqual(len(win._selected_by_task_id[t2]), 1)
                self.assertEqual(win._selected_by_task_id[t2][0]["filename"], "task2_proof.pdf")

                # 6th file on task #1 must be rejected without touching task #1 or task #2
                added6, err6 = win._add_files_for_task(t1, [files[5]], show_dialogs=False)
                self.assertEqual(added6, 0)
                self.assertIn("tối đa 5", err6 or "")
                self.assertEqual(len(win._selected_by_task_id[t1]), 5)
                self.assertEqual(len(win._selected_by_task_id[t2]), 1)

                # Submit task #1 via internal submit hook (window closes on success)
                win._submit_task(t1)
                self.assertEqual(len(submitted), 1)
                self.assertEqual(submitted[0][0], t1)
                self.assertEqual([x["filename"] for x in submitted[0][1]], [f"math_{i+1}.png" for i in range(5)])
                self.assertEqual(
                    base64.b64decode(submitted[0][1][0]["content_base64"]),
                    PNG_BYTES + b"0",
                )
            finally:
                root.destroy()


if __name__ == "__main__":
    unittest.main()
