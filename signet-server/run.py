"""실행기: python3 -I -B run.py <watch|verify|collect|serve|enroll|deploy|repos|admin|notify>

-I(격리 모드)에서는 PYTHONPATH 와 현재 폴더가 무시되므로, 이 파일의 위치만 경로에 넣는다.
"""
import os
import runpy
import sys

PARTS = ("watch", "verify", "collect", "serve", "enroll", "deploy", "repos", "admin", "notify")
if len(sys.argv) < 2 or sys.argv[1] not in PARTS or (len(sys.argv) > 2 and sys.argv[1] not in ("deploy", "admin")):
    sys.exit(f"사용법: run.py <{'|'.join(PARTS)}>")
os.umask(0o022)             # systemd 와 같게. root 의 umask 가 077 이면 명령이 만든 설정을 감시 프로세스(signet 계정)이 읽지 못한다
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
part = sys.argv[1]
del sys.argv[1]            # 프로세스는 자기 인자만 본다 (deploy --stack …, admin add-account …)
runpy.run_module(f"signet.{part}", run_name="__main__")
