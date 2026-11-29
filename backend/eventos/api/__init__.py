from flask import Flask


def register_blueprints(app: Flask) -> None:
    from . import (auth, budget, checkin, events, guests, health, media_routes, photos,
                   public, raffles, schedule, streaming, vendors, zones)
    for mod in (health, auth, events, guests, checkin, zones, raffles, schedule,
                vendors, streaming, photos, budget, public, media_routes):
        app.register_blueprint(mod.bp, url_prefix='/api')
