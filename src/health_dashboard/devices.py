"""One name per device, however Google spells it.

Google renamed "Pixel Watch 3" to "Google Pixel Watch 3" in December 2026, for
new data and for days it had already delivered. The scores read one watch by
name, so they stopped at the rename, and re-read days were stored twice. Every
place a device name enters from Google passes it through `device_name`.
"""


def device_name(name: str | None) -> str | None:
    """`name` without the maker Google now puts before its watches."""
    return name.removeprefix("Google ") if name and name.startswith("Google Pixel Watch") else name
