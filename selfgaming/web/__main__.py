"""Run with: python -m selfgaming.web"""

import uvicorn

if __name__ == "__main__":
    uvicorn.run("selfgaming.web.app:app", host="0.0.0.0", port=8430, reload=False)
