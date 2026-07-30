from application_engine.base.ApplicationProviderFactory import registry
from application_engine.providers.common import FormApplicationProvider, ProviderSelectors


@registry.register("greenhouse")
class GreenhouseApplicationProvider(FormApplicationProvider):
    provider_name = "greenhouse"
    url_patterns = [r"(?:boards|job-boards)\.greenhouse\.io", r"grnh\.se"]
    selectors = ProviderSelectors(
        form=("#application_form", "form[action*='applications']"),
        resume=("input[type=file][name*='resume' i]", "#resume"),
        cover_letter=("input[type=file][name*='cover' i]", "#cover_letter"),
        portfolio=("input[type=file][name*='portfolio' i]",),
        attachments=("input[type=file][name*='attachment' i]",),
        submit=("#submit_app", "button[type=submit]", "input[type=submit]"),
        confirmation=(".application-confirmation", "#application_confirmation"),
    )

