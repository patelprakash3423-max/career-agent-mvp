from application_engine.base.ApplicationProviderFactory import registry
from application_engine.providers.common import FormApplicationProvider, ProviderSelectors


@registry.register("workday")
class WorkdayApplicationProvider(FormApplicationProvider):
    provider_name = "workday"
    url_patterns = [r"myworkdayjobs\.com", r"wd\d+\.myworkdayjobs\.com"]
    selectors = ProviderSelectors(
        form=("form", "[data-automation-id='applyFlowPage']"),
        resume=("input[type=file][data-automation-id*='resume' i]", "input[type=file]"),
        cover_letter=("input[type=file][data-automation-id*='cover' i]",),
        portfolio=("input[type=file][data-automation-id*='portfolio' i]",),
        attachments=("input[type=file][data-automation-id*='attachment' i]",),
        submit=("[data-automation-id='bottom-navigation-next-button']", "button:has-text('Submit')"),
        confirmation=("[data-automation-id='congratulationsPage']", "text=Application Submitted"),
    )

