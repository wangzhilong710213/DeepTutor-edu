"""教育扩展 API 路由组（教师域/家长域）。

通过独立 router 注入现有 FastAPI app（``include_router``），
不修改现有路由文件。统一响应格式：:

    {"ok": true,  "data": {...}, "error": null}
    {"ok": false, "data": null, "error": {"code": "...", "message": "..."}}
"""
