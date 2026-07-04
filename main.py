#!/usr/bin/env python3
"""FB Marketplace Manager - Entry Point"""
import uvicorn

if __name__ == "__main__":
    uvicorn.run("app.app:app", host="127.0.0.1", port=8501, reload=False)
