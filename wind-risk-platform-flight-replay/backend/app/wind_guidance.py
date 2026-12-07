"""Wind-aware queue ordering; never a feasibility mask or pruning bound.

The point's optimistic passage time selects its ten-minute frame. Actual search
labels and full-voyage validation still use their own accumulated flight time.
"""
import heapq
import math
from time import monotonic

import numpy as np

from .planning_control import checkpoint
from .route_service import EARTH_RADIUS_KM, haversine_km
from .routing import NEIGHBOURS
from .wrf_native_schema import NATIVE_WRF_TIME_MODEL

MODEL='TEN_MINUTE_PASSAGE_WIND_ORDER_V1'


class WindGuidance:
    def __init__(self,weather,start,rows,cols):
        self.weather,self.grid=weather,weather.grid
        self.rows,self.cols=set(rows),set(cols)
        self.potentials={}
        self.seconds=0.
        began=monotonic()
        lon,lat=np.meshgrid(self.grid.lons,self.grid.lats)
        h=np.sin(np.radians(lat-start[1])/2)**2+math.cos(math.radians(start[1]))*np.cos(np.radians(lat))*np.sin(np.radians(lon-start[0])/2)**2
        distance=12742*np.arcsin(np.sqrt(np.clip(h,0,1)))
        passage=weather.request.departure_at.timestamp()+distance*1000/weather.speed
        stamps=np.floor(passage/600)*600
        times=np.asarray([value for value,_ in weather.dataset.frames])
        left=np.clip(np.searchsorted(times,stamps,side='right')-1,0,len(times)-1)
        u,v=np.empty(lon.shape),np.empty(lon.shape)
        for index in np.unique(left):
            checkpoint()
            mask=left==index
            a=weather.dataset.frames[index][1]
            ua,va=weather.full_fields[a.valid_time]
            u[mask],v[mask]=ua[mask],va[mask]
            if weather.dataset.time_model!=NATIVE_WRF_TIME_MODEL and index+1<len(times) and abs(times[index+1]-times[index]-3600)<.001:
                b=weather.dataset.frames[index+1][1]
                ub,vb=weather.full_fields[b.valid_time]
                alpha=np.clip((stamps[mask]-times[index])/3600,0,1)
                u[mask]+=alpha*(ub[mask]-ua[mask]);v[mask]+=alpha*(vb[mask]-va[mask])
        magnitude=np.hypot(u,v)
        weights,thresholds=weather.config.weights,weather.config.thresholds
        risk=np.clip((magnitude-thresholds.safe_wind_speed)/max(1e-9,thresholds.max_wind_speed-thresholds.safe_wind_speed),0,1)
        exposure=np.clip(magnitude/max(1e-9,thresholds.max_wind_speed),0,1)**2
        # Missing/nominally dangerous cells retain a finite priority. They may
        # become safe at another arrival time, and must remain searchable.
        self.density=weights.alpha_distance+weights.beta_wind*np.nan_to_num(risk,nan=1)+weights.epsilon_wind_exposure*np.nan_to_num(exposure,nan=1)
        # On a rectilinear grid, both diagonals in a rectangle have the
        # same spherical length and the same four corner exposure weights.
        # Share these undirected guidance costs; real flight edges remain
        # directional and are evaluated at their actual passage times.
        lat=np.radians(np.asarray(self.grid.lats,dtype=float))
        lon=np.radians(np.asarray(self.grid.lons,dtype=float))
        dlat=np.sin(np.diff(lat)[:,None]/2)**2
        dlon=np.sin(np.diff(lon)[None,:]/2)**2
        coslat=np.cos(lat)[:,None]
        def km(h):
            return 2*EARTH_RADIUS_KM*np.arcsin(np.sqrt(np.clip(h,0.,1.)))
        adjacent_rows=np.maximum(self.density[1:],self.density[:-1])
        self.vertical=km(dlat)*adjacent_rows
        self.horizontal=km(coslat*coslat*dlon)*np.maximum(self.density[:,1:],self.density[:,:-1])
        self.diagonal=km(dlat+coslat[1:]*coslat[:-1]*dlon)*np.maximum(adjacent_rows[:,:-1],adjacent_rows[:,1:])
        self.seconds=monotonic()-began

    def point(self,node):
        return float(self.grid.lons[node[1]]),float(self.grid.lats[node[0]])

    def _frontier(self,target):
        pending,queue={},[]
        rows=sorted(self.rows,key=lambda row:abs(float(self.grid.lats[row])-target[1]))[:2]
        cols=sorted(self.cols,key=lambda col:abs(float(self.grid.lons[col])-target[0]))[:2]
        for row in rows:
            for col in cols:
                node=(row,col)
                cost=haversine_km(self.point(node),target)*self.density[node]
                pending[node]=cost;heapq.heappush(queue,(cost,node))
        return {},pending,queue

    def potential(self,target,until=None):
        if target not in self.potentials:
            self.potentials[target]=self._frontier(target)
        settled,pending,queue=self.potentials[target]
        if until in settled or not queue: return settled
        began=monotonic()
        count=0
        while queue:
            cost,node=heapq.heappop(queue)
            if cost!=pending.get(node): continue
            del pending[node]
            settled[node]=cost
            count+=1
            if count%256==0: checkpoint()
            row,col=node
            for dr,dc in NEIGHBOURS:
                other=(row+dr,col+dc)
                if other[0] not in self.rows or other[1] not in self.cols or other in settled: continue
                r,c=min(row,other[0]),min(col,other[1])
                edges=self.diagonal if dr and dc else self.vertical if dr else self.horizontal
                candidate=cost+edges[r,c]
                if candidate<pending.get(other,math.inf):
                    pending[other]=candidate;heapq.heappush(queue,(candidate,other))
            # Pause only after relaxing this node. Future queries resume
            # the same Dijkstra wavefront and receive a settled potential.
            if node==until: break
        self.seconds+=monotonic()-began
        return settled

    def hint(self,point,target):
        row=int(np.abs(self.grid.lats-point[1]).argmin())
        col=int(np.abs(self.grid.lons-point[0]).argmin())
        value=self.potential(target,until=(row,col)).get((row,col))
        if value is not None: return value
        return haversine_km(point,target)*self.weather.config.weights.alpha_distance
