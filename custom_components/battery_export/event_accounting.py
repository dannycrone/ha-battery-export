"""Observed signed net grid energy across the WHOLE event, including imports."""
from math import isfinite

class EventMeter:
 def __init__(self,ledger=None):self.ledger=ledger or {};self.previous=None
 def observe(self,event,stamp,grid_w,settings):
  # Grid positive = import. Never infer through an outage or across revisions.
  if not event.get('available') or event.get('simulated') or not event.get('approved') or event.get('direction')!='export':
   self.previous=None;return
  key=event['id'];start=event['start'];end=event['end']
  if not all(isfinite(v) for v in (stamp,grid_w,start,end)):self.previous=None;return
  if not start<=stamp<=end+settings['freshness_seconds']:return
  row=self.ledger.setdefault(key,dict(start=start,end=end,net_kwh=0.,export_kwh=0.,import_kwh=0.,covered_seconds=0.,reward_p=settings.get('event_reward',0),supplier_export_p=settings.get('event_export_price',settings['export_price']),supplier_import_p=settings['day_price']))
  previous=self.previous
  if previous and previous[0]==key and stamp>previous[1]:
   a=max(start,previous[1]);b=min(end,stamp);elapsed=stamp-previous[1]
   if b>a and elapsed<=settings['freshness_seconds']:
    # Linear interpolation clipped to exact event boundaries; split sign at zero.
    p0=previous[2]+(grid_w-previous[2])*(a-previous[1])/elapsed
    p1=previous[2]+(grid_w-previous[2])*(b-previous[1])/elapsed
    seconds=b-a
    if p0*p1<0:
     fraction=abs(p0)/(abs(p0)+abs(p1));parts=[(p0,0.,seconds*fraction),(0.,p1,seconds*(1-fraction))]
    else:parts=[(p0,p1,seconds)]
    for left,right,duration in parts:
     energy=(left+right)/2*duration/3600000
     row['net_kwh']-=energy
     row['import_kwh' if energy>0 else 'export_kwh']+=abs(energy)
    row['covered_seconds']+=seconds
  self.previous=(key,stamp,grid_w)
  # Retain a compact event history; source changes/cancellations never grant control.
  self.ledger=dict(sorted(self.ledger.items(),key=lambda p:p[1]['start'])[-60:])
 def summaries(self):
  out=[]
  for key,r in sorted(self.ledger.items(),key=lambda p:p[1]['start'],reverse=True):
   row=dict(r,id=key,estimated_axle_gbp=round(max(0,r['net_kwh'])*r['reward_p']/100,3),
    estimated_supplier_gbp=round((r['export_kwh']*r['supplier_export_p']-r['import_kwh']*r['supplier_import_p'])/100,3),
    coverage_percent=round(min(100,r['covered_seconds']/max(1,r['end']-r['start'])*100),1),
    note='Local estimate from observed meter power; missing intervals omitted. Supplier/Axle smart-meter settlement is authoritative.')
   out.append(row)
  return out[:12]
