"""v1.1 T12：境外模型开关——打开后路由跳过境外模型，只剩境外模型时按 AI 不可用处理；llm_calls 记录地区。"""
import os
import subprocess
import sys
import tempfile
import textwrap

from tests.test_roles import ROOT


def test_overseas_switch():
    data = tempfile.mkdtemp(prefix="hb_rg_")
    script = textwrap.dedent("""
        from app import db
        from app.ai import gateway as G
        from app.ai.providers import ChatResult, Provider, register

        @register("fake-json")
        class FakeJson(Provider):
            requires_key = False
            def chat(self, parts, json_mode=False):
                return ChatResult('{"ok": true}')

        from app.ai.catalog import default_region
        db.conn()
        assert default_region("anthropic") == "overseas" and default_region("qwen") == "domestic" and default_region("ollama") == "local"
        s1 = db.insert("schools", name="一校", teacher_code="RG0001", created_at=0)
        s2 = db.insert("schools", name="二校", teacher_code="RG0002", created_at=0, no_overseas_ai=1)
        g = G.Gateway.from_dict({"models": {"ovs": {"provider": "fake-json", "model": "x", "region": "overseas"},
                                            "cn": {"provider": "fake-json", "model": "y", "region": "domestic"}},
                                 "routes": {"grade": ["ovs", "cn"], "solve": ["ovs"]}})
        G.current_school.set(s1)
        assert g.names_for("grade") == ["ovs", "cn"] and g.enabled("solve")
        g.ask_json("grade", "请返回 JSON")
        G.current_school.set(s2)
        assert g.names_for("grade") == ["cn"] and not g.enabled("solve")
        for _ in range(3):
            g.ask_json("grade", "请返回 JSON")
        try:
            g.ask_json("solve", "x"); raise SystemExit("应拒绝")
        except G.LLMError as e:
            assert "境外" in str(e)
        rows = db.q("SELECT school_id, model_name, region FROM llm_calls")
        assert {(r["model_name"], r["region"]) for r in rows if r["school_id"] == s2} == {("cn", "domestic")}
        assert any(r["region"] == "overseas" for r in rows if r["school_id"] == s1)
        # 关闭开关后恢复正常路由
        db.run("UPDATE schools SET no_overseas_ai=0 WHERE id=?", s2)
        assert g.names_for("grade") == ["ovs", "cn"]
        print("OK")
    """)
    r = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env={**os.environ, "DATA_DIR": data}, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, r.stderr[-2500:]
