"""测试全局环境：确保运行时引擎跟随各测试设置的 DATABASE_URL（SQLite），

不被 backend/.env 的 DB_APP_URL（生产应用角色）泄漏覆盖，避免测试连到真实库。
"""

import atexit
import os
import tempfile
from pathlib import Path

# 必须在任何 app 模块导入前设置：防止先被收集的测试模块触发 settings 缓存后连到真实 PostgreSQL。
_TEST_DIR = tempfile.TemporaryDirectory(prefix="agent_scope_tests_")
atexit.register(_TEST_DIR.cleanup)
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{Path(_TEST_DIR.name) / 'test.db'}"
os.environ["DB_APP_URL"] = ""
os.environ["RATE_LIMIT_ENABLED"] = "false"
os.environ["SEED_DEMO_USERS"] = "false"
# 测试强制 Redis 不可达：stream_manager / 限流走进程内回退，保证确定性与隔离。
os.environ["REDIS_HOST"] = "127.0.0.1"
os.environ["REDIS_PORT"] = "1"