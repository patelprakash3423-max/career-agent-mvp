from application_engine.base.ApplicationProviderFactory import registry
from application_engine.providers.common import FormApplicationProvider, ProviderSelectors


@registry.register("ashby")
class AshbyApplicationProvider(FormApplicationProvider):
    provider_name = "ashby"
    url_patterns = [r"jobs\.ashbyhq\.com", r"ashbyhq\.com/.+/application"]
    selectors = ProviderSelectors(
        form=("form", "[data-testid='application-form']"),
        resume=("input[type=file][name*='resume' i]", "input[type=file]"),
        cover_letter=("input[type=file][name*='cover' i]",),
        portfolio=("input[type=file][name*='portfolio' i]",),
        attachments=("input[type=file][name*='attachment' i]",),
        submit=("button[type=submit]", "button:has-text('Submit Application')"),
        confirmation=("[data-testid='application-confirmation']", "text=Application submitted"),
    )

