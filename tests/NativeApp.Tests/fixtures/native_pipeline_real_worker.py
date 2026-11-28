"""Run the production worker dispatcher with an isolated synthetic source.

An optional expire mode changes only in-process TTL constants so Native tests can
exercise expiry behavior without waiting ten minutes. No account discovery or
real data source is enabled by this bootstrap.
"""
import sys
from pathlib import Path

project, root, demo_path, mode = map(Path, sys.argv[1:5])
assert root.is_dir() and demo_path.is_file()
sys.path.insert(0, str(project / "src" / "PythonWorker"))
import worker

if str(mode) == "expire":
    import wechat_memory.global_search as global_search
    from wechat_memory.page_sessions import PageSessionLimits, PageSessionManager

    global_search.SESSION_TTL_SECONDS = 0
    global_search.KEYWORD_PAGE_TTL_SECONDS = 0
    original_init = PageSessionManager.__init__

    def initialize_expiring_manager(self, *, limits=None):
        original_init(self, limits=limits if limits is not None else PageSessionLimits(ttl_seconds=0))

    PageSessionManager.__init__ = initialize_expiring_manager

protocol_out = sys.stdout.buffer
sys.stdout = sys.stderr
raise SystemExit(worker.serve(
    sys.stdin.buffer,
    protocol_out,
    str(demo_path),
    str(root / "jobs"),
    str(root / "scenes.json"),
    str(root / "models"),
))
