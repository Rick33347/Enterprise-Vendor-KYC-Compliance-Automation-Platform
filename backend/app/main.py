from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.API.router import router as kyc_router
from app.API.vendors import router as vendors_router
from app.core.config import CORS_ORIGINS
from app.db.database import engine, Base
from app.db import models

Base.metadata.create_all(bind=engine)

app = FastAPI(
    title="Enterprise Vendor KYC & Compliance API",
    version="1.0.0",
)

# Allow React frontend (Vite default port 5173) to call this API
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(kyc_router)
app.include_router(vendors_router)


@app.get("/")
def health_check():
    return {"status": "online", "message": "Vendor eKYC API is running"}