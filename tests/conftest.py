"""测试环境：默认不强制二次验证（v1.1 T17），否则平台管理员和校长每个测试都要先绑定验证器。
专门的 tests/test_v11_mfa.py 会以 MFA_ENFORCE=1 启动服务验证强制规则。"""
import os

os.environ.setdefault("MFA_ENFORCE", "0")
os.environ.setdefault("SCHEDULER", "0")
