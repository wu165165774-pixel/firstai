from fastapi import Request

from fastapi.responses import JSONResponse


from app.core.exceptions import NovelForgeException
from app.core.errors import ErrorCode
from app.llm.exceptions import TextModelPolicyError


async def text_model_policy_exception_handler(
    request: Request, exc: TextModelPolicyError
):
    return JSONResponse(
        status_code=422,
        content={"code": ErrorCode.PROVIDER_ERROR, "message": str(exc), "data": None},
    )



async def novelforge_exception_handler(
    request: Request,
    exc: NovelForgeException
):

    return JSONResponse(

        status_code=400,

        content={
            "code": exc.code,
            "message": exc.message,
            "data": None
        }
    )
