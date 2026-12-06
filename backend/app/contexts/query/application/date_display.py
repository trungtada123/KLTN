"""Date display shared by Query answer builders."""


def display_iso_day(value: str) -> str:
    year, month, day = value.split("-")
    return f"{day}/{month}/{year}"
