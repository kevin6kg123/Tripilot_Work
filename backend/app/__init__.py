import mimetypes

# Some Windows registries map .js to text/plain, which breaks ES module loading.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
