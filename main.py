import sys

if "--self-test" in sys.argv or "--smoke" in sys.argv:
    from qa import main
    raise SystemExit(main())

from app import run
raise SystemExit(run())
