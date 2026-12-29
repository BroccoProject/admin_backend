from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from api.routers.imports import router as imports_router
from api.routers.recipes import router as recipes_router
from api.routers.reference import router as reference_router
from api.routers.roadmaps import router as roadmaps_router
from api.routers.settings import router as settings_router
from api.routers.sites import router as sites_router
from api.routers.step_photos import router as step_photos_router
from api.routers.auth import router as auth_router
from api.routers.access_requests import router as access_requests_router
from domain.exceptions import ChangedMeanwhileError, InvalidInputError
from infrastructure.storage import FOLDER
from pydantic import ValidationError

app = FastAPI(title="Brokulak Admin Panel API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:4200",
        "http://127.0.0.1:4200",
        "https://broccoproject.github.io",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.exception_handler(InvalidInputError)
async def invalid_input(_: Request, error: InvalidInputError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(error)})


@app.exception_handler(ChangedMeanwhileError)
async def changed_meanwhile(_: Request, error: ChangedMeanwhileError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(error)})


@app.exception_handler(ValidationError)
async def invalid_values(_: Request, error: ValidationError) -> JSONResponse:
    first = error.errors()[0]
    field = " ".join(str(part) for part in first["loc"]).replace("_", " ")
    return JSONResponse(status_code=422, content={"detail": f"{field}: {first['msg']}"})


app.include_router(imports_router, prefix="/api/v1")
app.include_router(recipes_router, prefix="/api/v1")
app.include_router(reference_router, prefix="/api/v1")
app.include_router(roadmaps_router, prefix="/api/v1")
app.include_router(sites_router, prefix="/api/v1")
app.include_router(step_photos_router, prefix="/api/v1")
app.include_router(settings_router, prefix="/api/v1")
app.include_router(auth_router, prefix="/api/v1")
app.include_router(access_requests_router, prefix="/api/v1")

FOLDER.mkdir(parents=True, exist_ok=True)
app.mount("/media", StaticFiles(directory=FOLDER), name="media")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
