import uvicorn
import os

if __name__ == "__main__":
    print("Starting FinAdv AI Backend Server...")
    print("REST API Docs will be available at http://127.0.0.1:8000/docs")
    uvicorn.run("backend.main:app", host="127.0.0.1", port=8000, reload=True)
