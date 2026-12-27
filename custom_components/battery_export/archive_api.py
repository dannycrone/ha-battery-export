"""Authenticated CSV transfer; archives are never exposed under /local."""
from pathlib import Path
import zipfile,json,tempfile
from .heating_context import parse_exports,merge_context
from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.util import dt as dt_util
from .archive import import_archive
from .learning_backup import make_backup,restore_backup

class ArchiveView(HomeAssistantView):
    url='/api/battery_export/archive/{filename}'
    name='api:battery_export:archive'
    requires_auth=True
    def __init__(self,ctrl):self.ctrl=ctrl

    async def get(self,request,filename):
        if filename=='learning-backup.zip':
            async with self.ctrl.learner.archive_lock:
                path=await self.ctrl.hass.async_add_executor_job(make_backup,self.ctrl.hass.config.path('battery_export_data'))
            return web.FileResponse(path,headers={'Content-Disposition':'attachment; filename="battery-export-learning-backup.zip"','Cache-Control':'no-store'})
        if filename not in ('hourly.csv','daily.csv','yearly.csv','weather.csv','provenance.csv','station_daily.csv','heating-context.csv','ashp-reconstruction.csv','source-audit.json','ml-report.json','demand-attribution.csv','demand-daily.csv','demand-attribution.json','dispatch-journal.jsonl','event-estimates.json'):raise web.HTTPNotFound()
        path=Path(self.ctrl.hass.config.path('battery_export_data',filename))
        if not await self.ctrl.hass.async_add_executor_job(path.is_file):raise web.HTTPNotFound()
        return web.FileResponse(path,headers={'Content-Disposition':f'attachment; filename="battery-export-{filename}"','Cache-Control':'no-store'})

    async def post(self,request,filename):
        c=self.ctrl
        if not request['hass_user'].is_admin:raise web.HTTPForbidden()
        if filename not in ('restore.csv','restore.zip','econet.csv'):raise web.HTTPNotFound()
        if c.settings['enabled'] or c.session:raise web.HTTPConflict(text='Disable export and wait for idle first')
        if c.refreshing_profile:raise web.HTTPConflict(text='Learning is refreshing; retry when it finishes')
        chunks=[];size=0
        async for chunk in request.content.iter_chunked(65536):
            size+=len(chunk)
            if size>50*1024*1024:raise web.HTTPRequestEntityTooLarge(max_size=50*1024*1024,actual_size=size)
            chunks.append(chunk)
        root=Path(c.hass.config.path('battery_export_data'))
        def stage():
            root.mkdir(parents=True,exist_ok=True)
            if filename=='econet.csv':
                with tempfile.TemporaryDirectory() as tmp:
                    src=Path(tmp)/'portal.csv';src.write_bytes(b''.join(chunks))
                    rows,report=parse_exports([src],dt_util.DEFAULT_TIME_ZONE)
                    if not rows:raise ValueError('No valid relevant telemetry in export')
                    merge_context(root,rows)
                (root/'heating-import.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
                return c.archive_info
            if filename=='restore.zip':return restore_backup(root,b''.join(chunks),dt_util.DEFAULT_TIME_ZONE)
            path=root/'uploaded-hourly.csv'
            # Preserve the previous upload as another recoverable copy.
            if path.exists():
                import shutil
                shutil.copy2(path,root/'previous-upload.csv')
            path.write_bytes(b''.join(chunks))
            return import_archive(root,path.name,dt_util.DEFAULT_TIME_ZONE)[1]
        try:
            async with c.learner.archive_lock:c.archive_info=await c.hass.async_add_executor_job(stage)
        except (ValueError,KeyError,UnicodeError,zipfile.BadZipFile) as err:raise web.HTTPBadRequest(text=str(err)) from err
        c.add_log('Authenticated CSV upload merged into cumulative archive')
        await c.refresh_profile()
        await c.save();c.publish()
        return web.json_response({'success':True,'archive':c.archive_info})
