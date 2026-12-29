import subprocess
import sys

from engine import config


def test_many_programs_can_start_on_an_empty_folder(tmp_path):
    """The app, the worker and its jobs all create the database if it is not there yet."""
    code = ("from concurrent.futures import ThreadPoolExecutor as T; from engine import database as d; "
            "list(T(6).map(lambda _: d.rows('SELECT 1 FROM instruments LIMIT 1'), range(6)))")
    for attempt in range(3):
        env = {"MI_DATA_DIR": str(tmp_path / str(attempt)), "PATH": "", "PYTHONPATH": str(config.ROOT)}
        started = [subprocess.Popen([sys.executable, "-c", code], env=env, cwd=config.ROOT, stderr=subprocess.PIPE)
                   for _ in range(4)]
        errors = [p.communicate(timeout=60)[1].decode() for p in started]
        assert [p.returncode for p in started] == [0] * 4, errors
