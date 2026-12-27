"""Trip photo guide and cached image proxy."""
from threading import Lock

import httpx
from fastapi import APIRouter, HTTPException, Response

from . import photos, store

router = APIRouter()
_write_lock = Lock()
_domains = ('amap.com', 'autonavi.com', 'wikimedia.org')
_limit = 16 * 1024 * 1024


def _lookup(trip_id, place_id):
    plan = store.get_trip(trip_id)
    if not plan or place_id not in plan['places']:
        raise HTTPException(404, '行程或地点不存在')
    return plan, plan['places'][place_id]


@router.get('/api/trips/{trip_id}/photos/{place_id}')
def guide(trip_id: str, place_id: str):
    plan, place = _lookup(trip_id, place_id)
    photo = place.get('photo') or {}
    if photos.eligible(place) and (not isinstance(place.get('gallery'), list) or
                                   not all(photo.get(k) for k in ('poses', 'spots', 'refs'))):
        draft = dict(place)
        photos.enrich_photos({'places': {place_id: draft}, 'request': plan.get('request', {})})
        with _write_lock:
            plan, place = _lookup(trip_id, place_id)
            place.update(gallery=draft['gallery'], photo=draft['photo'])
            store.save_trip(plan)
    return {'gallery': place.get('gallery') or [], 'photo': place.get('photo') or {}}


def _mime(data):
    for signature, kind in [(b'\xff\xd8\xff', 'jpeg'), (b'\x89PNG\r\n\x1a\n', 'png'),
                            (b'GIF87a', 'gif'), (b'GIF89a', 'gif')]:
        if data.startswith(signature):
            return 'image/' + kind
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return 'image/webp'
    raise HTTPException(415, '不支持的图片格式')


@router.get('/api/img')
def image(url: str):
    try:
        target = httpx.URL(url)
    except (httpx.InvalidURL, ValueError):
        raise HTTPException(400, '图片地址无效')
    if (target.scheme not in ('https', 'http') or target.userinfo or target.port is not None
            or not any(target.host == d or target.host.endswith('.' + d) for d in _domains)):
        raise HTTPException(403, '图片地址不允许')
    target = target.copy_with(scheme='https')
    path = photos.cache_path(str(target), '.img')
    try:
        data = path.read_bytes()
    except OSError:
        headers = {'User-Agent': photos.UA}
        if not target.host.endswith('wikimedia.org'):
            headers['Referer'] = 'https://www.amap.com/'
        try:
            with httpx.stream('GET', target, headers=headers, timeout=10, follow_redirects=False) as res:
                res.raise_for_status()
                body = bytearray()
                for chunk in res.iter_bytes(65536):
                    if len(body) + len(chunk) > _limit:
                        raise HTTPException(413, '图片过大')
                    body.extend(chunk)
                data = bytes(body)
        except httpx.HTTPError:
            raise HTTPException(502, '图片获取失败')
        _mime(data)
        photos.save_cache(path, data)
    return Response(data, media_type=_mime(data), headers={'Cache-Control': 'public, max-age=86400',
                                                           'X-Content-Type-Options': 'nosniff'})
