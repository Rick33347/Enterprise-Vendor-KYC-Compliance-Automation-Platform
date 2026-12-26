// Backend base URL. Override per environment with VITE_API_URL (see .env.example).
export const API_BASE =
  import.meta.env.VITE_API_URL || "http://127.0.0.1:8000/api/v1";
