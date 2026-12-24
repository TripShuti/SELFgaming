"""Run with: python -m selfgaming.web"""

import uvicorn

from selfgaming.log import setup_logging

if __name__ == "__main__":
    setup_logging()
    uvicorn.run(
        "selfgaming.web.app:app",
        host="0.0.0.0",
        port=8430,
        reload=False,
        log_config=None,
        access_log=False,
    )
