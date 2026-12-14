"""Route adapters for application forms: one module per route, each a FormRoute (shared.py) with its own host and flow.

Browser code lives only here (the architecture test enforces it). register_all() adds every route to the registry in
resource_access/application_access.py, once. The apply manager calls it when it is imported.

Reed is not registered: its apply flow needs a sign-in that does not hold, so Reed adverts are applied to by hand.
reed.py is kept for when that is fixed; add ReedRoute() back to adapters() to turn it on.

Routes not listed (Workday, iCIMS, Taleo, a company's own careers site) stay manual: the advert is applied to by hand.
"""

from __future__ import annotations

from jobbot.resource_access import application_access
from jobbot.resource_access.applications.ashby import AshbyRoute
from jobbot.resource_access.applications.greenhouse import GreenhouseRoute
from jobbot.resource_access.applications.lever import LeverRoute
from jobbot.resource_access.applications.linkedin import LinkedInRoute
from jobbot.resource_access.applications.smartrecruiters import SmartRecruitersRoute
from jobbot.resource_access.applications.workable import WorkableRoute


def adapters() -> list[application_access.RouteAdapter]:
    return [
        AshbyRoute(),
        GreenhouseRoute(),
        LeverRoute(),
        WorkableRoute(),
        SmartRecruitersRoute(),
        LinkedInRoute(),
    ]


def register_all() -> None:
    """Add each route to the registry, once: a name already registered is left alone."""
    known = {route.name for route in application_access.ROUTES}
    for adapter in adapters():
        if adapter.name not in known:
            application_access.register(adapter)
