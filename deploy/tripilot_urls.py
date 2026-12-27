"""Include before the host site's catch-all URL patterns."""
from django.http import FileResponse
from django.urls import path

def start(request):
    return FileResponse(open("/srv/tripilot/current/portal/index.html","rb"), content_type="text/html; charset=utf-8")

urlpatterns = [path("",start,name="tripilot")]
