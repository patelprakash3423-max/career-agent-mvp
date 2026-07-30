from application_engine.base.ApplicationProviderFactory import registry
from application_engine.providers.common import FormApplicationProvider, ProviderSelectors


@registry.register("teamtailor")
class TeamtailorApplicationProvider(FormApplicationProvider):
    provider_name = "teamtailor"
    url_patterns = [r"teamtailor\.com", r"career\.[^/]+/.+jobs"]
    selectors = ProviderSelectors(
        form=("form", "[data-controller*='application']"),
        resume=("input[type=file][name*='resume' i]", "input[type=file][name*='cv' i]"),
        cover_letter=("input[type=file][name*='cover' i]",),
        portfolio=("input[type=file][name*='portfolio' i]",),
        attachments=("input[type=file][name*='attachment' i]",),
        submit=("button[type=submit]", "button:has-text('Send application')"),
        confirmation=("[data-testid='application-success']", "text=Thank you for your application"),
    )

