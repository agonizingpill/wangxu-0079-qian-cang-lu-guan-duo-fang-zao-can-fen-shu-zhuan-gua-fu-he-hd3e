"""Mount checked-in rooms, portion service and witnessed transfer."""
from fastapi import APIRouter
from domain import counter_routes, stay_routes, transfer_routes

router = APIRouter()
for section in (stay_routes, counter_routes, transfer_routes):
    router.include_router(section.router)
