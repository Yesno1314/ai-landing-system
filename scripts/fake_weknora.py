"""本机假 WeKnora 服务（仅本地联调/截图用，不连生产）。

启动：python3 fake_weknora.py [port]
GET  /api/v1/knowledge-bases  列出知识库
POST /api/v1/knowledge-search 检索
要求 Header: X-API-Key: demo-key
"""
import json
import http.server
import socketserver
import sys

KBS = [{"id": "kb-1", "name": "公司制度库", "type": "document", "knowledge_count": 12},
       {"id": "kb-2", "name": "税务政策库", "type": "document", "knowledge_count": 30}]
HITS = [{"id": "c-1", "content": "阿米巴经营核算表以「巴」为利润中心，单位时间附加值 =（总收入 − 总费用）÷ 总劳动时间。"
                                "每月 5 日前由各巴长填报，经营会计复核后在经营会议上逐巴公布。",
         "knowledge_id": "k-9", "knowledge_title": "阿米巴经营核算办法（2026 修订）", "score": 0.91,
         "metadata": {"page": 3}},
        {"id": "c-2", "content": "单位时间附加值低于 800 元/小时的巴，需在下月经营会上提交改善计划。",
         "knowledge_id": "k-10", "knowledge_title": "经营会议规则", "score": 0.62, "metadata": {}}]
KW = ["阿米巴", "单位时间", "附加值"]
KEY = "demo-key"


class H(http.server.BaseHTTPRequestHandler):
    def _send(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.headers.get("X-API-Key") != KEY:
            return self._send({"success": False, "error": "unauthorized"}, 401)
        if self.path.startswith("/api/v1/knowledge-bases"):
            return self._send({"success": True, "data": KBS})
        self._send({"success": False}, 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        p = json.loads(self.rfile.read(n).decode() or "{}")
        if self.headers.get("X-API-Key") != KEY:
            return self._send({"success": False, "error": "unauthorized"}, 401)
        q = p.get("query") or ""
        hits = [h for h in HITS if any(w in q for w in KW)][: int(p.get("match_count") or 3)]
        self._send({"success": True, "data": hits,
                    "meta": {"rerank": {"applied": bool(hits),
                                        "outcome": "ok" if hits else "all_below_threshold"}}})

    def log_message(self, *a):
        pass


class S(socketserver.ThreadingTCPServer):
    allow_reuse_address = True


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 18093
    print("fake weknora on", port, flush=True)
    S(("127.0.0.1", port), H).serve_forever()
