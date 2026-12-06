"""Bootstrap explícito para Python -I: solo importar el proyecto de este script."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jv_supply.ipn_local_staging import main


if __name__ == '__main__':
    raise SystemExit(main())
