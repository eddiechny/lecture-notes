"""Notion flow against a fake server response list; the real API is exercised by running the app."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import config, notion, pipeline


def child(block_id, title):
    return {"type": "child_page", "id": block_id, "child_page": {"title": title}}


class FakeNotion(notion.Notion):
    def __init__(self, responses):
        super().__init__("token")
        self.responses, self.calls = list(responses), []

    def request(self, method, url, body=None):
        self.calls.append((method, url, body))
        return self.responses.pop(0)


NO_CHILDREN = {"results": [], "has_more": False}


class PublishTests(unittest.TestCase):
    def test_existing_page_is_left_alone(self):
        client = FakeNotion([{"results": [child("abc", "10-1")], "has_more": False}])
        self.assertEqual(client.publish("p", "10-1", "md"), (notion.page_url("abc"), False))
        self.assertEqual(len(client.calls), 1)

    def test_create_body_uses_markdown_v2_and_icon(self):
        client = FakeNotion([NO_CHILDREN, {"object": "page", "id": "new-id"}])
        url, created = client.publish("p", "10-1", "md")
        body = client.calls[1][2]
        self.assertTrue(created)
        self.assertEqual(url, "https://www.notion.so/newid")
        self.assertEqual((body["markdown_version"], body["markdown"], body["parent"]["page_id"]), ("v2", "md", "p"))
        self.assertEqual(body["icon"]["emoji"], "📝")
        self.assertNotIn("children", body)

    def test_async_task_is_followed_and_page_found_by_title(self):
        client = FakeNotion([NO_CHILDREN, {"object": "async_task", "id": "t1", "status": "queued", "poll_after_seconds": 0},
                             {"status": "running"}, {"status": "succeeded", "result": {}},
                             {"results": [child("made", "10-1")], "has_more": False}])
        with mock.patch("time.sleep"):
            self.assertEqual(client.publish("p", "10-1", "md"), (notion.page_url("made"), True))

    def test_failed_task_raises(self):
        client = FakeNotion([NO_CHILDREN, {"object": "async_task", "id": "t1"}, {"status": "failed", "error": {"code": "x"}}])
        with mock.patch("time.sleep"), self.assertRaises(notion.NotionError):
            client.publish("p", "10-1", "md")

    def test_overwrite_replaces_existing_content(self):
        client = FakeNotion([{"results": [child("abc", "10-1")], "has_more": False}, {"object": "page_markdown"}])
        client.publish("p", "10-1", "md", overwrite=True)
        method, url, body = client.calls[1]
        self.assertEqual((method, url), ("PATCH", "/pages/abc/markdown"))
        self.assertEqual(body["replace_content"]["new_str"], "md")

    def test_children_are_paged_through(self):
        client = FakeNotion([{"results": [], "has_more": True, "next_cursor": "c2"}, {"results": [child("z", "T")], "has_more": False}])
        self.assertEqual(client.find_child("p", "T"), "z")
        self.assertIn("start_cursor=c2", client.calls[1][1])

    def test_lost_connection_never_resends_a_create(self):
        client = notion.Notion("token")
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("read timed out")) as opened, self.assertRaises(notion.NotionError):
            client.request("POST", "/pages", {})
        self.assertEqual(opened.call_count, 1)

    def test_missing_token_is_a_clear_error(self):
        with self.assertRaises(notion.NotionError):
            notion.Notion("")


SIBLING = {"parent": {"type": "data_source_id", "data_source_id": "ds"}}
COLUMNS = {"properties": {"코드": {"type": "rich_text"}, "제목": {"type": "title"}}}
NO_ROWS = {"results": []}


class SubjectPageTests(unittest.TestCase):
    def test_existing_row_is_reused_without_creating(self):
        client = FakeNotion([SIBLING, COLUMNS, {"results": [{"id": "a-b"}]}])
        self.assertEqual(client.subject_page("s", "재료역학"), "ab")
        self.assertEqual(client.calls[2][:2], ("POST", "/data_sources/ds/query"))
        self.assertEqual(client.calls[2][2]["filter"], {"property": "제목", "title": {"equals": "재료역학"}})
        self.assertEqual(len(client.calls), 3)

    def test_new_row_goes_in_the_same_database_with_the_usual_header(self):
        client = FakeNotion([SIBLING, COLUMNS, NO_ROWS, {"object": "page", "id": "n-w"}])
        self.assertEqual(client.subject_page("s", "새 과목"), "nw")
        method, url, body = client.calls[3]
        self.assertEqual((method, url), ("POST", "/pages"))
        self.assertEqual(body["parent"], {"type": "data_source_id", "data_source_id": "ds"})
        self.assertEqual(body["properties"]["제목"]["title"][0]["text"]["content"], "새 과목")
        self.assertIn("참고 링크", body["markdown"])

    def test_page_outside_a_database_is_a_clear_error(self):
        client = FakeNotion([{"parent": {"type": "page_id", "page_id": "p"}}])
        with self.assertRaises(notion.NotionError):
            client.subject_page("s", "새 과목")


class AddSubjectTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.manager = pipeline.Manager.__new__(pipeline.Manager)
        self.manager.subjects = [config.Subject("기존", str(self.root / "기존"), "sibling")]
        for patcher in (mock.patch.object(config, "SUBJECTS_FILE", self.root / "subjects.json"),
                        mock.patch.object(config, "load_env", return_value={"NOTION_TOKEN": "t"}),
                        mock.patch.object(notion.Notion, "subject_page", return_value="newpage")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_name_alone_fills_in_folder_and_page(self):
        subject = self.manager.add_subject("  새 과목 ")
        self.assertEqual((subject.name, subject.notion_page_id, subject.language), ("새 과목", "newpage", "auto"))
        self.assertEqual(Path(subject.folder), self.root / "새 과목")
        self.assertTrue((self.root / "새 과목" / "mp4").is_dir())
        self.assertEqual([s.name for s in config.load_subjects()], ["기존", "새 과목"])

    def test_bad_names_touch_nothing(self):
        for name in ("", "   ", "a/b", "..", "기존"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.manager.add_subject(name)
        notion.Notion.subject_page.assert_not_called()
        self.assertFalse(config.SUBJECTS_FILE.exists())

    def test_notion_failure_saves_nothing(self):
        notion.Notion.subject_page.side_effect = notion.NotionError("연결 안 됨")
        with self.assertRaises(notion.NotionError):
            self.manager.add_subject("새 과목")
        self.assertEqual(len(self.manager.subjects), 1)
        self.assertFalse((self.root / "새 과목").exists())


if __name__ == "__main__":
    unittest.main()
