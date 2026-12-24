# main_web.py
import sys

import uvicorn

if __name__ == "__main__":
    if "--reset-password" in sys.argv[1:]:
        from backend.auth import reset_from_terminal

        reset_from_terminal()
        sys.exit()

    print("[DEBUG] Starting from main_web.py")
    # Served by import string, with no module-scope import here, so the model
    # stack is loaded once by the server process rather than once by this
    # process and again by a child.
    #
    # Reload is off because the working directory holds the photo library and
    # watching it is expensive. For development with reload, run:
    #   uvicorn backend.api:app --reload --reload-dir backend --reload-dir analyzer
    uvicorn.run("backend.api:app", host="0.0.0.0", port=8000, reload=False)
