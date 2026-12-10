"""Values shared by more than one stack of the CDK app."""

__all__ = ["CORS_MAX_AGE_SECONDS", "LOCAL_FRONTEND_ORIGIN"]

# The origin of `npm run dev`; the CloudFront origin is passed in.
LOCAL_FRONTEND_ORIGIN = "http://localhost:5173"

# Browser preflight cache, the value the existing CORS setup documents.
CORS_MAX_AGE_SECONDS = 3000
