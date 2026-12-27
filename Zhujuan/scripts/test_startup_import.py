import os, sys, tempfile
tmp = tempfile.mkdtemp(prefix="zj_import_")
os.environ["ZHUJUAN_DATA"] = tmp
os.environ["ZHUJUAN_IMPORT_SQL"] = sys.argv[1] if len(sys.argv) > 1 else r"D:\zhujuan\backups\_exports\sql-20261228-014213.zip"
sys.path.insert(0, r"D:\comfyui\Zhujuan")
from app import config, db, backup
config.ensure_dirs(); db.init_db()
print("data dir:", tmp)
print("before", backup.sql_dump._counts()["projects"])
r = backup.maybe_import_on_startup()
print("result", r)
print("after", backup.sql_dump._counts())
print("again", backup.maybe_import_on_startup())
