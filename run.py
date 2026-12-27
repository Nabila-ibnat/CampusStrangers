"""Launch CampusStrangers locally on http://127.0.0.1:8000."""

import os
import uvicorn

if __name__ == "__main__":
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "8000"))
    print(f"\n  CampusStrangers running at http://{host}:{port}")
    print(f"  Admin passphrase (dev default): {os.getenv('ADMIN_PASSPHRASE', 'campus-admin-2026')}\n")
    uvicorn.run("backend.main:app", host=host, port=port, reload=False)
