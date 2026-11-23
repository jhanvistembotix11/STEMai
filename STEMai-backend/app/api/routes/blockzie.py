from fastapi import APIRouter

from app.models.schemas import (
    BlockzieReq,
    BlockzieXMLReq,
    RemoveTypeReq
)

from app.blockzie_agent import (
    open_blockzie,
    close_blockzie,
    inject_text_program,
    stop_all,
    clear_workspace,
    export_xml,
    remove_type,
    load_xml_program
)

router = APIRouter()


@router.post("/blockzie/open")
async def blockzie_open():
    return await open_blockzie()


@router.post("/blockzie/close")
async def blockzie_close():
    return await close_blockzie()


@router.post("/blockzie/inject")
async def blockzie_inject(req: BlockzieReq):
    return await inject_text_program(req.text, auto_start=req.auto_start, mode="inject")


@router.post("/blockzie/append")
async def blockzie_append(req: BlockzieReq):
    return await inject_text_program(req.text, auto_start=req.auto_start, mode="append")


@router.post("/blockzie/load_xml")
async def blockzie_load_xml(req: BlockzieXMLReq):
    return await load_xml_program(req.xml, auto_start=req.auto_start, mode=req.mode)


@router.post("/blockzie/stop")
async def blockzie_stop():
    return await stop_all()


@router.post("/blockzie/clear")
async def blockzie_clear():
    return await clear_workspace()


@router.get("/blockzie/export")
async def blockzie_export():
    return await export_xml()


@router.post("/blockzie/remove_type")
async def blockzie_remove_type(req: RemoveTypeReq):
    return await remove_type(req.block_type)


@router.get("/blockzie/debug_frames")
async def debug_frames():
    from app.blockzie_agent import _engine  # access the global directly
    
    eng = _engine  # don't call _ensure_engine — just read existing instance
    
    if eng is None:
        return {"ok": False, "error": "Engine not started. Call POST /blockzie/open first"}
    
    if eng._page is None:
        return {"ok": False, "error": "Page not open. Call POST /blockzie/open first"}

    results = []
    for i, fr in enumerate(eng._page.frames):
        try:
            info = await fr.evaluate("""() => {
                const B = window.Blockly || window.ScratchBlocks;
                if (!B) return {ok: false, reason: 'no Blockly/ScratchBlocks'};
                const ws = B.getMainWorkspace && B.getMainWorkspace();
                if (!ws) return {ok: false, reason: 'no workspace'};
                return {
                    ok: true,
                    kind: window.ScratchBlocks ? 'scratchblocks' : 'blockly',
                    isReadOnly: ws.isReadOnly ? ws.isReadOnly() : null,
                    isFlyout: !!ws.isFlyout,
                    blockCount: ws.getAllBlocks(false).length,
                    registeredTypes: Object.keys(B.Blocks||{}).length,
                    hasEventsFire: !!(B.Events && B.Events.fire),
                    hasEventsDisable: !!(B.Events && B.Events.disable),
                    eventsAPI: B.Events ? Object.keys(B.Events).filter(k => typeof B.Events[k] === 'function').join(',') : 'none'
                };
            }""")
            results.append({"index": i, "url": fr.url, "info": info})
        except Exception as e:
            results.append({"index": i, "url": fr.url, "error": str(e)})

    return {
        "ok": True,
        "total_frames": len(eng._page.frames),
        "selected_frame_url": eng._frame.url if eng._frame else None,
        "frames": results
    }

