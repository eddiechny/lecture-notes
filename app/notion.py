"""Official Notion REST API: create or replace a lecture page from Notion-flavored markdown."""
import json
import random
import time
import urllib.error
import urllib.request

API = "https://api.notion.com/v1"
VERSION = "2026-03-11"
ICON = {"type": "emoji", "emoji": "📝"}
REJECTED_STATUS = {429, 529}  # the server refused before doing anything
RETRY_STATUS = REJECTED_STATUS | {500, 502, 503, 504}
TASK_TIMEOUT = 300
SUBJECT_PAGE = "## 참고 링크\n\n---\n"  # the header every subject page starts with


class NotionError(RuntimeError):
    pass


def page_url(page_id):
    return "https://www.notion.so/" + page_id.replace("-", "")


class Notion:
    def __init__(self, token):
        if not token:
            raise NotionError("노션 토큰이 없어요. 설정에서 넣어 주세요.")
        self.token = token

    def request(self, method, url, body=None):
        url = url if url.startswith("http") else API + url
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Authorization": f"Bearer {self.token}", "Notion-Version": VERSION, "Content-Type": "application/json"}
        for attempt in range(6):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers, method=method), timeout=120) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")
                # a POST that may have gone through is never resent; the title lookup on retry finds its page
                safe = e.code in REJECTED_STATUS or (e.code in RETRY_STATUS and method != "POST")
                if safe and attempt < 5:
                    time.sleep(float(e.headers.get("Retry-After") or 2 ** attempt) + random.random())
                    continue
                raise NotionError(self._explain(e.code, detail)) from e
            except OSError as e:  # connection errors and read timeouts
                if method == "POST" or attempt == 5:
                    raise NotionError(f"노션 연결이 끊겼어요. 다시 시도하면 중복 없이 이어져요: {e}") from e
                time.sleep(2 ** attempt)

    @staticmethod
    def _explain(status, detail):
        if status == 401:
            return "노션 토큰이 올바르지 않아요. 설정에서 다시 넣어 주세요."
        if status in (403, 404):
            return "노션 통합이 이 과목 페이지에 연결되지 않았어요. 페이지의 '연결'에서 통합을 추가해 주세요."
        return f"노션 오류 {status}: {detail[:400]}"

    def bot_name(self):
        return self.request("GET", "/users/me").get("name", "")

    def find_child(self, parent_id, title):
        """Return the id of the subpage titled title, or None."""
        cursor = ""
        while True:
            page = self.request("GET", f"/blocks/{parent_id}/children?page_size=100{cursor}")
            for block in page["results"]:
                if block["type"] == "child_page" and block["child_page"]["title"] == title:
                    return block["id"]
            if not page.get("has_more"):
                return None
            cursor = f"&start_cursor={page['next_cursor']}"

    def _finish(self, response):
        """Follow an async_task to its end. Returns the task's result, or the response if it was synchronous."""
        if response.get("object") != "async_task":
            return response
        deadline = time.time() + TASK_TIMEOUT
        task = response
        while time.time() < deadline:
            time.sleep(max(task.get("poll_after_seconds") or 2, 1))
            task = self.request("GET", f"/async_tasks/{response['id']}")
            if task["status"] == "succeeded":
                return task.get("result") or {}
            if task["status"] == "failed":
                raise NotionError(f"노션 처리 실패: {json.dumps(task.get('error'), ensure_ascii=False)[:400]}")
        raise NotionError("노션 처리가 5분 안에 끝나지 않았어요. 다시 시도하면 중복 없이 이어져요.")

    def create_page(self, parent_id, title, markdown):
        result = self._finish(self.request("POST", "/pages", {
            "markdown_version": "v2",
            "parent": {"type": "page_id", "page_id": parent_id},
            "properties": {"title": {"title": [{"type": "text", "text": {"content": title}}]}},
            "icon": ICON,
            "markdown": markdown,
            "allow_async": True,
        }))
        page_id = result.get("id") if result.get("object") == "page" else None
        page_id = page_id or self.find_child(parent_id, title)
        if not page_id:
            raise NotionError("페이지를 만들었지만 주소를 찾지 못했어요.")
        return page_id

    def subject_page(self, sibling_id, name):
        """Return the id of the page titled name in sibling_id's database, creating it only if it isn't there."""
        source = self.request("GET", f"/pages/{sibling_id}")["parent"].get("data_source_id")
        if not source:
            raise NotionError("기존 과목 페이지가 데이터베이스 안에 없어서 새 페이지를 만들 수 없어요. 과목 관리에서 주소를 직접 넣어 주세요.")
        columns = self.request("GET", f"/data_sources/{source}")["properties"]
        title = next(column for column, spec in columns.items() if spec["type"] == "title")

        def find():
            rows = self.request("POST", f"/data_sources/{source}/query",
                                {"filter": {"property": title, "title": {"equals": name}}, "page_size": 1})["results"]
            return rows[0]["id"] if rows else None
        page_id = find()
        if not page_id:
            result = self._finish(self.request("POST", "/pages", {
                "markdown_version": "v2",
                "parent": {"type": "data_source_id", "data_source_id": source},
                "properties": {title: {"title": [{"type": "text", "text": {"content": name}}]}},
                "markdown": SUBJECT_PAGE,
                "allow_async": True,
            }))
            page_id = result["id"] if result.get("object") == "page" else find()
        if not page_id:
            raise NotionError("페이지를 만들었지만 주소를 찾지 못했어요.")
        return page_id.replace("-", "")

    def replace_page(self, page_id, markdown):
        self._finish(self.request("PATCH", f"/pages/{page_id}/markdown", {
            "markdown_version": "v2",
            "type": "replace_content",
            "replace_content": {"new_str": markdown},
            "allow_async": True,
        }))

    def publish(self, parent_id, title, markdown, overwrite=False):
        """Return (url, created). An existing page is left alone unless overwrite is set."""
        existing = self.find_child(parent_id, title)
        if existing and not overwrite:
            return page_url(existing), False
        if existing:
            self.replace_page(existing, markdown)
            return page_url(existing), True
        return page_url(self.create_page(parent_id, title, markdown)), True
