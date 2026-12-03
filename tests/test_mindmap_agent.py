import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
# 运行数据一律写临时目录，必须在 import app / wbcore 之前设好，测试不往仓库根目录写 auth.json、chat/ 等（L6）
import atexit as _atexit
import os as _os
import shutil as _shutil
import tempfile as _tempfile
_WB_TEST_STATE = _tempfile.mkdtemp(prefix="wb-test-state-")
_os.environ["WB_STATE_DIR"] = _WB_TEST_STATE
_atexit.register(_shutil.rmtree, _WB_TEST_STATE, True)
import json
import shutil
import os
import tempfile
import time
import unittest
from unittest.mock import patch

import agentq
from wbcore import mindmap as store
from packs.mindmap import agent as mm_agent
from packs.mindmap import tasks as mm_tasks
from wbcore.chat import CHAT_AGENTS


class MindMapAgentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="wbp-mindmap-agent-test-")
        cls.old_paths = (store.MINDMAP_DIR, store.MINDMAP_FILE, store.MINDMAP_LOCK)
        store.MINDMAP_DIR = cls.temp.name
        store.MINDMAP_FILE = os.path.join(cls.temp.name, "mindmap.json")
        store.MINDMAP_LOCK = os.path.join(cls.temp.name, "mindmap.lock")

    @classmethod
    def tearDownClass(cls):
        store.MINDMAP_DIR, store.MINDMAP_FILE, store.MINDMAP_LOCK = cls.old_paths
        cls.temp.cleanup()

    def setUp(self):
        for name in os.listdir(self.temp.name):
            path = os.path.join(self.temp.name, name)
            if os.path.isfile(path):
                os.remove(path)
            elif os.path.isdir(path):      # data/mindmaps/（多张导图）、mindmap_undo/
                shutil.rmtree(path)
        self.a1, self.a2 = [a[0] for a in CHAT_AGENTS[:2]]

    def payload(self, agents=None, sources=None, request_id=None):
        return {
            "request_id": request_id or "f" * 32,
            "base_revision": store.mindmap_load()["revision"],
            "agents": agents or [self.a1],
            "sources": sources or {
                "map": True, "records": [], "notes": [], "todos": [],
                "private_chats": [], "groups": [],
            },
        }

    def source_patches(self, chats=None, groups=None):
        return (
            patch.object(mm_agent, "work_records_load", return_value=[]),
            patch.object(mm_agent, "notes_load", return_value=[]),
            patch.object(mm_agent, "todos_load", return_value=[]),
            patch.object(mm_agent, "chat_load", side_effect=chats or (lambda _conv: [])),
            patch.object(mm_agent, "groups_load", return_value=groups or []),
        )

    def test_prompt_builder_preserves_ids_and_serializes_json_schema(self):
        prompt = mm_agent._request_prompt("a" * 32, self.a1, 7, {"only": "selected"})
        self.assertIn("[MINDMAP_SUGGESTION:" + "a" * 32, prompt)
        self.assertIn('"base_revision":7', prompt)
        self.assertIn('"request_id":"' + "a" * 32 + '"', prompt)
        self.assertIn('"only":"selected"', prompt)
        self.assertIn("只能使用下面这份本次明确选择的上下文", prompt)

    def test_unselected_private_materials_and_chat_are_not_read(self):
        payload = self.payload(sources={"map": True, "records": [], "notes": [], "todos": [],
                                        "private_chats": [], "groups": []})
        with patch.object(mm_agent, "work_records_load", side_effect=AssertionError("unselected records read")), \
             patch.object(mm_agent, "notes_load", side_effect=AssertionError("unselected notes read")), \
             patch.object(mm_agent, "todos_load", side_effect=AssertionError("unselected calendar read")), \
             patch.object(mm_agent, "chat_load", side_effect=AssertionError("unselected chat read")):
            preview = mm_agent.build_preview(payload)
        self.assertEqual(len(preview["previews"]), 1)

    def test_only_explicitly_selected_work_material_rows_enter_each_prompt(self):
        record_id, todo_id = "a" * 32, "b" * 32
        payload = self.payload(agents=[self.a1, self.a2], sources={
            "map": False, "records": [record_id], "notes": ["7"], "todos": [todo_id],
            "private_chats": [], "groups": [],
        })
        with patch.object(mm_agent, "work_records_load", return_value=[
                 {"id": record_id, "content": "已勾选工作灵感"}, {"id": "c" * 32, "content": "未勾选工作内容"}]), \
             patch.object(mm_agent, "notes_load", return_value=[
                 {"id": 7, "text": "已勾选随手记"}, {"id": 8, "text": "未勾选随手记"}]), \
             patch.object(mm_agent, "todos_load", return_value=[
                 {"id": todo_id, "title": "已勾选日历事项"}, {"id": "d" * 32, "title": "未勾选日历事项"}]), \
             patch.object(mm_agent, "chat_load", side_effect=AssertionError("unselected chat read")), \
             patch.object(mm_agent, "groups_load", return_value=[]):
            preview = mm_agent.build_preview(payload)
        for item in preview["previews"]:
            self.assertIn("已勾选工作灵感", item["prompt"])
            self.assertIn("已勾选随手记", item["prompt"])
            self.assertIn("已勾选日历事项", item["prompt"])
            self.assertNotIn("未勾选工作内容", item["prompt"])
            self.assertNotIn("未勾选随手记", item["prompt"])
            self.assertNotIn("未勾选日历事项", item["prompt"])

    def test_private_chat_defaults_to_owner_and_cross_share_requires_per_source_consent(self):
        request_id = "1" * 32
        chat_rows = {
            self.a1: [
                {"id": 10, "from": "user", "text": "仅选中的私聊灵感"},
                {"id": 11, "from": self.a1, "text": "未选择的其他消息"},
            ],
        }
        selected = self.payload(
            agents=[self.a1, self.a2], request_id=request_id,
            sources={"map": True, "records": [], "notes": [], "todos": [],
                     "private_chats": [{"agent": self.a1, "message_ids": ["10"],
                                        "recipients": [self.a1], "allow_cross_share": False}],
                     "groups": []})
        patches = self.source_patches(chats=lambda conv: chat_rows.get(conv, []))
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            preview = mm_agent.build_preview(selected)
        prompts = {item["agent"]: item["prompt"] for item in preview["previews"]}
        self.assertIn("仅选中的私聊灵感", prompts[self.a1])
        self.assertNotIn("仅选中的私聊灵感", prompts[self.a2])
        self.assertNotIn("未选择的其他消息", prompts[self.a1])

        invalid = json.loads(json.dumps(selected))
        invalid["sources"]["private_chats"][0]["recipients"] = [self.a2]
        with self.assertRaisesRegex(ValueError, "跨 Agent 分享"):
            with self.source_patches(chats=lambda conv: chat_rows.get(conv, []))[0], \
                 self.source_patches(chats=lambda conv: chat_rows.get(conv, []))[1], \
                 self.source_patches(chats=lambda conv: chat_rows.get(conv, []))[2], \
                 self.source_patches(chats=lambda conv: chat_rows.get(conv, []))[3], \
                 self.source_patches(chats=lambda conv: chat_rows.get(conv, []))[4]:
                mm_agent.build_preview(invalid)

        allowed = json.loads(json.dumps(invalid))
        allowed["sources"]["private_chats"][0]["allow_cross_share"] = True
        patches = self.source_patches(chats=lambda conv: chat_rows.get(conv, []))
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            shared = mm_agent.build_preview(allowed)
        shared_prompts = {item["agent"]: item["prompt"] for item in shared["previews"]}
        self.assertIn("仅选中的私聊灵感", shared_prompts[self.a2])

    def test_group_chat_is_a_distinct_source_and_maps_only_to_selected_recipients(self):
        selected = self.payload(
            agents=[self.a1, self.a2], request_id="2" * 32,
            sources={"map": False, "records": [], "notes": [], "todos": [],
                     "private_chats": [],
                     "groups": [{"id": "g-abcdef", "message_ids": ["31"], "recipients": [self.a2]}]})
        groups = [{"id": "g-abcdef", "name": "项目群", "members": [self.a1, self.a2]}]
        patches = self.source_patches(chats=lambda conv: [{"id": 31, "from": "user", "text": "群里选中的方案"}] if conv == "g-abcdef" else [], groups=groups)
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            preview = mm_agent.build_preview(selected)
        prompts = {item["agent"]: item["prompt"] for item in preview["previews"]}
        self.assertNotIn("群里选中的方案", prompts[self.a1])
        self.assertIn("群里选中的方案", prompts[self.a2])
        self.assertNotIn("群里选中的方案", prompts[self.a1])

    def test_busy_agent_prevalidation_sends_to_none(self):
        selected = self.payload(agents=[self.a1, self.a2], request_id="3" * 32)
        patches = self.source_patches()
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            preview = mm_agent.build_preview(selected)
        send_payload = {"selection": selected, "preview_hash": preview["preview_hash"]}
        with patch.object(mm_agent, "agent_unreplied", side_effect=lambda aid: [{"id": 9}] if aid == self.a2 else []), \
             patch.object(mm_agent, "chat_append") as append:
            result = mm_agent.send_requests(send_payload)
        self.assertEqual(result["sent"], [])
        self.assertEqual(result["blocked"], [self.a2])
        append.assert_not_called()

    def proposal_messages(self, request_id, agent, operations, extra=None):
        prompt = "[MINDMAP_SUGGESTION:%s:%s:0] request" % (request_id, agent)
        proposal = {"request_id": request_id, "base_revision": 0, "summary": "按已选信息整理", "operations": operations}
        if extra:
            proposal.update(extra)
        return [
            {"id": 101, "from": "user", "text": prompt},
            {"id": 102, "from": agent, "text": json.dumps(proposal, ensure_ascii=False)},
        ]

    def test_background_tasks_restore_notify_once_cancel_and_applied(self):
        rid = "5" * 32
        ops = [{"op": "set_title", "title": "后台任务"}]
        mm_tasks.record({"request_id": rid, "base_revision": 0, "sent": [{"agent": self.a1, "name": "甲"}]})
        mm_tasks.record({"request_id": "bad", "sent": [{"agent": self.a1}]})          # 编号不对：不登记
        mm_tasks.record({"request_id": "6" * 32, "sent": []})                          # 没发出去：不登记
        pending = [{"id": 101, "from": "user", "text": "[MINDMAP_SUGGESTION:%s:%s:0] request" % (rid, self.a1)}]
        said = []
        with patch.object(mm_agent, "chat_load", return_value=pending):
            rows = mm_tasks.list_tasks(mm_agent)
            self.assertEqual([(t["request_id"], t["agents"][0]["status"]) for t in rows], [(rid, "pending")])
            mm_tasks.tick(mm_agent, said.append)
            self.assertEqual(said, [], "还没回来不提醒")
        with patch.object(mm_agent, "chat_load", return_value=self.proposal_messages(rid, self.a1, ops)):
            self.assertEqual(mm_tasks.list_tasks(mm_agent)[0]["agents"][0]["status"], "ready")
            mm_tasks.tick(mm_agent, said.append)
            mm_tasks.tick(mm_agent, said.append)
            self.assertEqual(len(said), 1, "每个任务只提醒一次")
            self.assertIn("1 份可审核", said[0])
            mm_tasks.mark_applied(rid, self.a1, 1)
            self.assertEqual(mm_tasks.list_tasks(mm_agent)[0]["agents"][0]["applied"], 1)
        self.assertEqual(os.stat(os.path.join(self.temp.name, "mindmap_agent_tasks.json")).st_mode & 0o777, 0o600)
        self.assertFalse(mm_tasks.is_cancelled(rid))
        mm_tasks.update(rid, "cancel")
        self.assertTrue(mm_tasks.is_cancelled(rid))
        with patch.object(mm_agent, "chat_load", return_value=pending):
            self.assertEqual(mm_tasks.list_tasks(mm_agent), [], "取消的不再恢复")
        with self.assertRaises(ValueError):
            mm_tasks.update("x", "cancel")
        with self.assertRaises(ValueError):
            mm_tasks.update(rid, "delete")
        with self.assertRaises(LookupError):
            mm_tasks.update("7" * 32, "cancel")
        # 坏文件：备份后当成空，不拖垮页面
        with open(os.path.join(self.temp.name, "mindmap_agent_tasks.json"), "w") as f:
            f.write("{broken")
        self.assertEqual(mm_tasks.list_tasks(mm_agent), [])
        # 过期（7 天前）的任务不再保留
        mm_tasks.record({"request_id": "8" * 32, "sent": [{"agent": self.a1}]})
        d = mm_tasks._load()
        d["8" * 32]["created"] -= 8 * 86400
        mm_tasks._save(d)
        self.assertEqual(mm_tasks._load(), {})

    def test_reviewed_apply_persists_undo_and_restores_previous_map(self):
        request_id = "4" * 32
        ops = [{"op": "set_title", "title": "Agent 建议标题"}]
        with patch.object(mm_agent, "chat_load", return_value=self.proposal_messages(request_id, self.a1, ops)):
            proposal = mm_agent.parse_proposal(self.a1, request_id)
            self.assertEqual(proposal["status"], "ready")
            applied = mm_agent.apply_selected(self.a1, request_id, [0])
        self.assertEqual(applied["map"]["revision"], 1)
        self.assertEqual(applied["map"]["title"], "Agent 建议标题")
        self.assertTrue(mm_agent.undo_status()["available"])
        undo_file = os.path.join(self.temp.name, "mindmap_agent_undo.json")
        self.assertEqual(os.stat(undo_file).st_mode & 0o777, 0o600)
        undone = mm_agent.undo_last()
        self.assertEqual(undone["map"]["revision"], 2)
        self.assertEqual(undone["map"]["title"], "新建思维导图")
        self.assertFalse(mm_agent.undo_status()["available"])
        self.assertFalse(os.path.exists(undo_file))

    def test_invalid_schema_and_stale_revision_cannot_apply_or_undo_over_manual_edits(self):
        request_id = "5" * 32
        ops = [{"op": "set_title", "title": "Agent 标题"}]
        with patch.object(mm_agent, "chat_load", return_value=self.proposal_messages(request_id, self.a1, ops, {"unexpected": True})):
            self.assertEqual(mm_agent.parse_proposal(self.a1, request_id)["status"], "invalid")
            with self.assertRaises(ValueError):
                mm_agent.apply_selected(self.a1, request_id, [0])

        request_id = "6" * 32
        with patch.object(mm_agent, "chat_load", return_value=self.proposal_messages(request_id, self.a1, ops)):
            mm_agent.apply_selected(self.a1, request_id, [0])
        current = store.mindmap_load()
        store.mindmap_save({**current, "title": "用户后续修改"})
        with self.assertRaises(store.MindMapConflict):
            mm_agent.undo_last()
        self.assertEqual(store.mindmap_load()["title"], "用户后续修改")
        self.assertFalse(mm_agent.undo_status()["available"])

    def test_queue_payload_and_legacy_view_isolate_dedicated_suggestion(self):
        request_id = "7" * 32
        now = time.time()
        request = {"id": 3, "from": "user", "text": "[MINDMAP_SUGGESTION:%s:%s:0]\nselected-only" % (request_id, self.a1), "ts": now - 60}
        history = [
            {"id": 1, "from": "user", "text": "unselected old private history", "ts": now - 300},
            {"id": 2, "from": self.a1, "text": "old reply", "ts": now - 200},
            request,
        ]
        q = agentq.Queue(os.path.join(self.temp.name, "tasks.json"), lambda conv: history,
                         lambda *args, **kwargs: 10, lambda *args: None, lambda *args: None,
                         lambda *args: None, lambda: [self.a1])
        q.extra = lambda: self.fail("mind-map task must not receive the live workbench summary")
        task = q.next(self.a1, "instance-1", wait=0)
        self.assertIsNotNone(task)
        self.assertEqual(task["new"], [request])
        self.assertEqual(task["context"], [])
        self.assertNotIn("workbench", task)
        self.assertEqual(agentq.legacy_context(history, [request]), [])
        self.assertEqual(agentq.legacy_visible_messages(history), history[:2])
        proposal = {"request_id": request_id, "base_revision": 0, "summary": "建议标题",
                    "operations": [{"op": "set_title", "title": "建议标题"}]}
        mm_reply = {"id": 4, "from": self.a1, "text": json.dumps(proposal)}
        self.assertEqual(agentq.legacy_visible_messages(history + [mm_reply]), history[:2])

    def test_completed_mindmap_reply_is_excluded_from_later_ordinary_task_context(self):
        request_id = "c" * 32
        request = {"id": 2, "from": "user",
                   "text": "[MINDMAP_SUGGESTION:%s:%s:0]\nselected-only" % (request_id, self.a1)}
        proposal = {"request_id": request_id, "base_revision": 0, "summary": "导图建议内容",
                    "operations": [{"op": "set_title", "title": "导图建议内容"}]}
        reply = {"id": 3, "from": self.a1, "text": json.dumps(proposal, ensure_ascii=False)}
        ordinary = {"id": 4, "from": "user", "text": "继续处理普通工作"}
        history = [
            {"id": 1, "from": "user", "text": "普通历史消息"},
            request, reply, ordinary,
        ]
        q = object.__new__(agentq.Queue)
        q.st = {self.a1: {"done_upto": request["id"], "stall": []}}
        q.who = None
        q.extra = None
        pending = q._pending(self.a1, history)
        self.assertEqual(pending, [ordinary])

        task = q._payload({"id": "task-1", "agent": self.a1, "conv": self.a1,
                           "upto": ordinary["id"]}, history, pending)
        self.assertEqual(task["new"], [ordinary])
        self.assertEqual(task["context"], [history[0]])
        self.assertNotIn(reply, task["context"], "思维导图建议回复不能混入后续普通任务上下文")

    def test_reply_classifier_requires_complete_schema_and_matching_request(self):
        request_id = "9" * 32
        request = {"id": 10, "from": "user",
                   "text": "[MINDMAP_SUGGESTION:%s:%s:4]\nselected context" % (request_id, self.a1)}
        proposal = {"request_id": request_id, "base_revision": 4, "summary": "整理已选内容",
                    "operations": [{"op": "set_title", "title": "建议标题"}]}
        valid_reply = {"id": 11, "from": self.a1, "text": json.dumps(proposal)}
        self.assertTrue(agentq.is_mindmap_reply(valid_reply, [request, valid_reply]))
        self.assertFalse(agentq.is_mindmap_reply(valid_reply), "分类必须有同会话请求作为关联依据")

        ordinary_text = {"id": 11, "from": self.a1,
                         "text": '接口示例包含 "request_id": "%s"，但这只是普通回复。' % request_id}
        quoted_chat = {"id": 11, "from": self.a1,
                       "text": '引用上一条聊天：`"request_id": "%s"`，不是思维导图结果。' % request_id}
        incomplete_json = {"id": 11, "from": self.a1,
                           "text": json.dumps({"request_id": request_id})}
        unrelated_json = {"id": 11, "from": self.a1,
                          "text": json.dumps({**proposal, "request_id": "a" * 32})}
        for ordinary in (ordinary_text, quoted_chat, incomplete_json):
            self.assertFalse(agentq.is_mindmap_reply(ordinary, [request, ordinary]))
            self.assertEqual(agentq.legacy_visible_messages([ordinary]), [ordinary])
        self.assertFalse(agentq.is_mindmap_reply(unrelated_json, [request, unrelated_json]))

        other_agent_request = {"id": 10, "from": "user",
                               "text": "[MINDMAP_SUGGESTION:%s:%s:4]" % (request_id, self.a2)}
        self.assertFalse(agentq.is_mindmap_reply(valid_reply, [other_agent_request, valid_reply]))
        other_revision_request = {"id": 10, "from": "user",
                                  "text": "[MINDMAP_SUGGESTION:%s:%s:5]" % (request_id, self.a1)}
        self.assertFalse(agentq.is_mindmap_reply(valid_reply, [other_revision_request, valid_reply]))

        # A request_id-shaped quote in ordinary Agent prose must still count as the last reply,
        # rather than leaving the user's message in Queue._pending for duplicate dispatch.
        q = object.__new__(agentq.Queue)
        q.st = {self.a1: {"done_upto": 0, "stall": []}}
        ordinary_history = [
            {"id": 1, "from": "user", "text": "请解释接口字段"},
            {"id": 2, "from": self.a1, "text": ordinary_text["text"]},
        ]
        q.load = lambda _conv: ordinary_history
        self.assertEqual(q._pending(self.a1, ordinary_history), [])

    def test_mindmap_request_marker_only_matches_first_protocol_line(self):
        request_id = "8" * 32
        marker = "[MINDMAP_SUGGESTION:%s:%s:0]" % (request_id, self.a1)
        valid = {"from": "user", "text": marker + "\n[MINDMAP_FORK:%s:2:2:4]" % ("a" * 32)}
        self.assertTrue(agentq.is_mindmap_request(valid))
        self.assertFalse(agentq.is_mindmap_request({"from": "user", "text": "quoted: " + marker}))
        self.assertFalse(agentq.is_mindmap_request({"from": "user", "text": "ordinary text\n" + marker}))
        self.assertFalse(agentq.is_mindmap_request({"from": self.a1, "text": marker}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
