from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from loguru import logger

from app.schema_migrations.service import SchemaMigrationService

schema_migration_service = SchemaMigrationService()
schema_migration_service.assert_no_newer_versions()

from app.api.health import router as health_router
from app.api.v1.agents import router as agent_router
from app.api.v1.chat import router as chat_router
from app.api.v1.consistency import router as consistency_router
from app.api.v1.external_knowledge import router as external_knowledge_router
from app.api.v1.memory import router as memory_router
from app.api.v1.retrieval import router as retrieval_router
from app.api.v1.temporal_graph import router as temporal_graph_router
from app.api.v1.providers import router as provider_router
from app.api.v1.prompts import router as prompt_router
from app.api.v1.workflows import router as workflow_router
from app.config.settings import settings
from app.core.exception_handler import (
    novelforge_exception_handler,
    text_model_policy_exception_handler,
)
from app.llm.exceptions import TextModelPolicyError
from app.core.exceptions import NovelForgeException
from app.core.middleware import RequestLogMiddleware
from app.core.auth import authorize_request, validate_auth_configuration
from app.core.deployment_security import validate_deployment_security
from app.fact_projection.service import fact_projection_service
from app.story_state.service import StoryStateService
from app.plugins.bootstrap import plugin_catalog_service, plugin_runtime_manager
from app.plugins.runtime import configured_permission_grants
from app.plugins.service import validate_plugin_configuration
from app.rag.consistency import memory_index_consistency_service
from app.knowledge.manager import external_knowledge_manager
from app.version import APP_VERSION


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Run NovelForge startup and shutdown tasks."""

    schema_status = schema_migration_service.assert_runtime_compatible()
    logger.info(
        "Schema compatibility check complete: "
        + ", ".join(
            f"{item.authority}=v{item.current_version}:{item.state}"
            for item in schema_status.authorities
        )
    )

    validate_auth_configuration()
    deployment_security = validate_deployment_security()
    logger.info(
        "Deployment security validation complete: "
        f"bind_host={deployment_security.bind_host}, "
        f"loopback_only={str(deployment_security.loopback_only).lower()}, "
        f"auth_enabled={str(deployment_security.auth_enabled).lower()}, "
        f"debug_enabled={str(deployment_security.debug_enabled).lower()}, "
        f"insecure_override={str(deployment_security.insecure_override).lower()}"
    )
    configured_permission_grants()
    validate_plugin_configuration(plugin_catalog_service)
    plugin_catalog = await plugin_runtime_manager.activate_enabled()
    logger.info(
        "Plugin catalog validation complete: "
        f"discovered={len(plugin_catalog.plugins)}, "
        f"enabled={len(plugin_catalog.configured_enabled)}, "
        f"execution_enabled={str(plugin_catalog.execution_enabled).lower()}, "
        f"active={len(plugin_catalog.active_plugins)}"
    )

    try:
        try:
            result = await memory_index_consistency_service.check_and_repair()

            if result.consistent:
                logger.info(
                    "Memory index startup check complete: "
                    f"sqlite_count={result.sqlite_count}, "
                    f"faiss_count={result.faiss_count_after}, "
                    f"rebuilt={result.rebuilt}"
                )
            else:
                logger.error(
                    "Memory index startup check failed: "
                    f"sqlite_count={result.sqlite_count}, "
                    f"faiss_count={result.faiss_count_after}, "
                    f"error={result.error}"
                )

        except Exception:
            logger.exception(
                "Unexpected memory index startup check failure. "
                "Backend will continue using SQLite."
            )

        try:
            result = await external_knowledge_manager.check_and_repair_index()
            logger.info(
                "External knowledge index startup check complete: "
                f"sqlite_count={result.sqlite_count}, "
                f"faiss_count={result.faiss_count_after}, "
                f"rebuilt={result.rebuilt}, "
                f"consistent={result.consistent}"
            )
        except Exception:
            logger.exception(
                "Unexpected external knowledge index startup check failure. "
                "Backend will continue using authoritative SQLite data."
            )

        try:
            recovered = await fact_projection_service.recover_incomplete(
                limit=1000
            )
            logger.info(
                "Accepted fact projection startup recovery complete: "
                f"processed={recovered}"
            )
        except Exception:
            logger.exception(
                "Unexpected accepted fact projection recovery failure. "
                "Backend will continue; pending projections remain retryable."
            )

        try:
            recovered = StoryStateService().recover_incomplete(limit=1000)
            logger.info(
                "Accepted Story State projection startup recovery complete: "
                f"processed={recovered}"
            )
        except Exception:
            logger.exception(
                "Unexpected Story State projection recovery failure. "
                "Backend will continue; pending projections remain retryable."
            )

        yield
    finally:
        await plugin_runtime_manager.deactivate_all()


app = FastAPI(
    title=settings.app_name,
    version=APP_VERSION,
    lifespan=lifespan,
)

app.add_middleware(RequestLogMiddleware)

app.add_exception_handler(
    NovelForgeException,
    novelforge_exception_handler,
)
app.add_exception_handler(TextModelPolicyError, text_model_policy_exception_handler)

protected_dependencies = [Depends(authorize_request)]

app.include_router(
    health_router,
    prefix="/api/v1",
    tags=["System"],
)

app.include_router(
    chat_router,
    prefix="/api/v1",
    tags=["LLM"],
    dependencies=protected_dependencies,
)

app.include_router(
    provider_router,
    prefix="/api/v1",
    tags=["LLM"],
    dependencies=protected_dependencies,
)

app.include_router(
    prompt_router,
    prefix="/api/v1",
    tags=["LLM"],
    dependencies=protected_dependencies,
)

app.include_router(
    memory_router,
    prefix="/api/v1",
    tags=["Memory"],
    dependencies=protected_dependencies,
)

app.include_router(
    retrieval_router,
    prefix="/api/v1",
    tags=["Retrieval"],
    dependencies=protected_dependencies,
)

app.include_router(
    temporal_graph_router,
    prefix="/api/v1",
    tags=["Temporal Graph"],
    dependencies=protected_dependencies,
)

app.include_router(
    consistency_router,
    prefix="/api/v1",
    tags=["Consistency"],
    dependencies=protected_dependencies,
)

app.include_router(
    external_knowledge_router,
    prefix="/api/v1",
    tags=["External Knowledge"],
    dependencies=protected_dependencies,
)

app.include_router(
    agent_router,
    prefix="/api/v1",
    tags=["Agents"],
    dependencies=protected_dependencies,
)

app.include_router(
    workflow_router,
    prefix="/api/v1",
    tags=["Workflows"],
    dependencies=protected_dependencies,
)

from app.api.v1.novels import router as novel_router

app.include_router(
    novel_router,
    prefix="/api/v1",
    tags=["Novel Planning"],
    dependencies=protected_dependencies,
)

from app.api.v1.arc_review import router as arc_review_router

app.include_router(
    arc_review_router,
    prefix="/api/v1",
    tags=["Arc Review"],
    dependencies=protected_dependencies,
)

from app.api.v1.book_review import router as book_review_router

app.include_router(
    book_review_router,
    prefix="/api/v1",
    tags=["Book Review"],
    dependencies=protected_dependencies,
)

from app.api.v1.book_editions import router as book_editions_router

app.include_router(
    book_editions_router,
    prefix="/api/v1",
    tags=["Book Edition"],
    dependencies=protected_dependencies,
)

from app.api.v1.planner import router as planner_router

app.include_router(
    planner_router,
    prefix="/api/v1",
    tags=["Planner"],
    dependencies=protected_dependencies,
)

from app.api.v1.story_bible_generation import (
    router as story_bible_generation_router,
)

app.include_router(
    story_bible_generation_router,
    prefix="/api/v1",
    tags=["Planner"],
    dependencies=protected_dependencies,
)

from app.api.v1.blueprints import router as blueprint_router

app.include_router(
    blueprint_router,
    prefix="/api/v1",
    tags=["Planner"],
    dependencies=protected_dependencies,
)

from app.api.v1.manuscripts import router as manuscript_router

app.include_router(
    manuscript_router,
    prefix="/api/v1",
    tags=["Manuscript"],
    dependencies=protected_dependencies,
)

from app.api.v1.story_state import router as story_state_router

app.include_router(
    story_state_router,
    prefix="/api/v1",
    tags=["Story State"],
    dependencies=protected_dependencies,
)

from app.api.v1.exports import router as export_router

app.include_router(
    export_router,
    prefix="/api/v1",
    tags=["Export"],
    dependencies=protected_dependencies,
)

from app.api.v1.orchestrations import router as orchestration_router

app.include_router(
    orchestration_router,
    prefix="/api/v1",
    tags=["Orchestrator"],
    dependencies=protected_dependencies,
)

from app.api.v1.auth import router as auth_router

app.include_router(
    auth_router,
    prefix="/api/v1",
    tags=["Authentication"],
)

from app.api.v1.plugins import router as plugin_router

app.include_router(
    plugin_router,
    prefix="/api/v1",
    tags=["Plugins"],
    dependencies=protected_dependencies,
)
