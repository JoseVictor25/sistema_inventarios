"""Entry point congelado del helper de producción."""
from desktop.preparador_datos import main

raise SystemExit(main(build_mode="production"))
