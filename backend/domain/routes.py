"""Mount checked-in rooms, portion service, witnessed transfer and weight versions."""
from fastapi import APIRouter
from domain import counter_routes, forecast_version_routes, stay_routes, transfer_routes

router = APIRouter()
for section in (stay_routes, counter_routes, forecast_version_routes, transfer_routes):
    router.include_router(section.router)
