"""Lossless transport for route polls; no changes to retained plans or scores."""
import gzip

from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response


def _gzip_accepted(header):
    for item in header.lower().split(','):
        name, *params = item.split(';')
        if name.strip() == 'gzip':
            try:
                return float(next((p.partition('=')[2] for p in params if p.partition('=')[0].strip() == 'q'), '1')) > 0
            except ValueError:
                return False
    return False


def _single_profile(state):
    result = state.get('result')
    profile = result and result.get('flight_profile')
    if not profile:
        return state
    # The planner returns the same analysis and segments twice for compatibility.
    # Never alias different or absent values (notably V3 and old saved plans).
    aliases = [key for key in ('analysis', 'segments') if key in profile and key in result
               and (result[key] is profile[key] or result[key] == profile[key])]
    if not aliases:
        return state
    return {**state, 'profile_aliases': aliases,
            'result': {k: v for k, v in result.items() if k not in aliases}}


def job_response(request, state, status_code=200):
    if request.query_params.get('view') == 'single-profile':
        state = _single_profile(state)
    headers = {'Cache-Control': 'private, no-store', 'Vary': 'Accept-Encoding'}
    try:
        response = JSONResponse(state, status_code=status_code, headers=headers)
    except TypeError:
        response = JSONResponse(jsonable_encoder(state), status_code=status_code, headers=headers)
    if len(response.body) < 2048 or not _gzip_accepted(request.headers.get('accept-encoding', '')):
        return response
    headers['Content-Encoding'] = 'gzip'
    return Response(gzip.compress(response.body, compresslevel=1), status_code=status_code,
                    media_type='application/json', headers=headers)
