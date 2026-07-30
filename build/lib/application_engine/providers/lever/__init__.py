from application_engine.base.ApplicationProviderFactory import registry
from application_engine.providers.common import FormApplicationProvider, ProviderSelectors


@registry.register("lever")
class LeverApplicationProvider(FormApplicationProvider):
    provider_name = "lever"
    url_patterns = [r"jobs(?:\.eu)?\.lever\.co", r"lever\.co/.+/apply"]
    selectors = ProviderSelectors(
        form=("form.application-form", "form[action*='apply']"),
        resume=("input[type=file][name='resume']", "input[type=file][data-qa='input-resume']"),
        cover_letter=("input[type=file][name*='cover' i]",),
        portfolio=("input[type=file][name*='portfolio' i]",),
        attachments=("input[type=file][name*='additional' i]",),
        submit=("button[type=submit]", ".postings-btn-submit"),
        confirmation=(".application-confirmation", ".thanks"),
    )

