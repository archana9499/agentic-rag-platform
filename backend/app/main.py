from contextlib import asynccontextmanager

from anyio import create_task_group, sleep, to_thread
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.agentic.service import AgentService
from app.api.agent import router as agent_router
from app.api.chat import router as chat_router
from app.api.documents import router as documents_router
from app.api.health import router as health_router
from app.api.search import router as search_router
from app.chat.llm import ChatError, LLMService
from app.chat.service import ChatService
from app.core.config import Settings
from app.core.demo import Demo, demo_settings
from app.core.luna import MODEL
from app.core.observability import Observability
from app.documents.service import DocumentService
from app.retrieval.embeddings import EmbeddingError, EmbeddingInputTooLong
from app.retrieval.service import RetrievalError, RetrievalService
from app.retrieval.vectors import CollectionConflict, VectorError


def create_app(settings: Settings | None = None) -> FastAPI:
    if settings is None:
        settings = Settings()
        if "llm_model" not in settings.model_fields_set:
            settings = settings.model_copy(update={"llm_model": MODEL})
    if settings.public_demo:
        settings = demo_settings(settings)
    elif settings.llm_model == MODEL:
        settings = settings.model_copy(update={"llm_retries": 0, "agent_max_turns": min(2, settings.agent_max_turns),
                                               "llm_max_output_tokens": min(700, settings.llm_max_output_tokens)})
    documents = DocumentService(settings)
    retrieval = RetrievalService(settings, documents.store)
    llm = LLMService(settings)
    agent = AgentService(settings, retrieval)
    observability = Observability(settings)
    demo = Demo(settings, documents, retrieval) if settings.public_demo else None

    async def cleanup_workspaces():
        while True:
            await sleep(60)
            await to_thread.run_sync(demo.cleanup)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await to_thread.run_sync(documents.store.initialize)
        try:
            if demo:
                await to_thread.run_sync(demo.initialize)
                for attempt in range(10):
                    try:
                        await to_thread.run_sync(demo.seed)
                        break
                    except VectorError:
                        if attempt == 9:
                            raise
                        await sleep(3)
                async with create_task_group() as tasks:
                    tasks.start_soon(cleanup_workspaces)
                    try:
                        yield
                    finally:
                        tasks.cancel_scope.cancel()
            else:
                yield
        finally:
            await to_thread.run_sync(observability.flush)
            await agent.close()
            await to_thread.run_sync(llm.close)
            await to_thread.run_sync(retrieval.vectors.client.close)

    application = FastAPI(
        title="AI Knowledge Intelligence Platform", version="0.5.0", lifespan=lifespan,
        docs_url=None if demo else "/docs", redoc_url=None if demo else "/redoc",
        openapi_url=None if demo else "/openapi.json",
    )
    application.state.demo = demo
    application.state.documents = documents
    application.state.retrieval = retrieval
    application.state.chat = ChatService(settings, retrieval, llm)
    application.state.agent = agent
    application.state.settings = settings
    application.state.observability = observability

    @application.exception_handler(ChatError)
    async def chat_error(_, error: ChatError):
        return JSONResponse({
            "detail": str(error), "code": error.code,
            "request_id": getattr(error, "request_id", None), "trace_id": getattr(error, "trace_id", None),
        }, status_code=error.status)

    @application.exception_handler(RetrievalError)
    @application.exception_handler(EmbeddingError)
    @application.exception_handler(VectorError)
    async def retrieval_error(_, error):
        status = error.status if isinstance(error, RetrievalError) else 503
        if isinstance(error, CollectionConflict):
            status = 409
        if isinstance(error, EmbeddingInputTooLong):
            status = 422
        result = {"detail": str(error)}
        if hasattr(error, "request_id"):
            result.update(request_id=error.request_id, trace_id=error.trace_id)
        return JSONResponse(result, status_code=status)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "DELETE"],
    )
    application.include_router(health_router)
    application.include_router(search_router, max_body_size=64 * 1024)
    application.include_router(chat_router, max_body_size=64 * 1024)
    application.include_router(agent_router, max_body_size=64 * 1024)
    # Allow multipart headers in addition to the exact PDF size limit.
    application.include_router(documents_router, max_body_size=settings.max_upload_bytes + 64 * 1024)
    if demo:
        application.middleware("http")(demo.middleware)

    @application.get("/demo-policy")
    def demo_policy():
        return {"enabled": demo is not None, "live_ai": bool(demo and settings.demo_live_ai)}

    @application.get("/readyz")
    def ready():
        try:
            response = retrieval.vectors.client.get("/readyz")
            if response.status_code == 200:
                return {"status": "ready"}
        except Exception:
            pass
        return JSONResponse({"status": "unavailable"}, 503)

    if settings.static_dir is not None:
        application.mount("/", StaticFiles(directory=settings.static_dir, html=True), name="frontend")
    return application
