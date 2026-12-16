from typing import Any

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse


def json_download(data: Any, filename: str) -> JSONResponse:
    """A JSON document the browser saves as a file rather than displays."""
    return JSONResponse(
        content=jsonable_encoder(data),
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
