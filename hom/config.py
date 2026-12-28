import typing as t
from os import environ
from pathlib import Path
from urllib.parse import urlsplit
from urllib.parse import urlunsplit

from dotenv import load_dotenv

__all__ = ("Config", "Constants")

load_dotenv()


def _int(var: str) -> int:
    return int(environ[var])


def _csv(var: str) -> t.Tuple[str, ...]:
    value = environ.get(var, "")
    return tuple(part.strip() for part in value.split(",") if part.strip())


def _running_in_docker() -> bool:
    return Path("/.dockerenv").exists()


def _container_host_url(var: str) -> str:
    value = environ[var]
    if not _running_in_docker():
        return value

    parsed = urlsplit(value)
    if parsed.hostname not in {"localhost", "127.0.0.1"}:
        return value

    auth = ""
    if parsed.username:
        auth = parsed.username
        if parsed.password:
            auth += f":{parsed.password}"
        auth += "@"

    port = f":{parsed.port}" if parsed.port is not None else ""
    return urlunsplit(parsed._replace(netloc=f"{auth}host.docker.internal{port}"))


@t.final
class Config:
    __slots__ = ()

    HOM_DISCORD_TOKEN: t.Final[str] = environ["HOM_DISCORD_TOKEN"]
    HOM_SUPPORT_CHANNEL: t.Final[int] = _int("HOM_SUPPORT_CHANNEL")
    HOM_TICKET_CATEGORY: t.Final[int] = _int("HOM_TICKET_CATEGORY")
    HOM_MOD_LOG_CHANNEL: t.Final[int] = _int("HOM_MOD_LOG_CHANNEL")
    HOM_PATREON_CHANNEL: t.Final[int] = _int("HOM_PATREON_CHANNEL")
    HOM_QUESTIONS_CHANNEL: t.Final[int] = _int("HOM_QUESTIONS_CHANNEL")
    HOM_FLAG_CHANNEL: t.Final[int] = _int("HOM_FLAG_CHANNEL")
    HOM_MOD_ROLE: t.Final[int] = _int("HOM_MOD_ROLE")
    HOM_API_CONSUMER_ROLE: t.Final[int] = int(
        environ.get("HOM_API_CONSUMER_ROLE") or "713452544164233296"
    )
    HOM_GROUP_LEADER_ROLE: t.Final[int] = _int("HOM_GROUP_LEADER_ROLE")
    SHARED_ADMIN_PASSWORD: t.Final[str] = environ["SHARED_ADMIN_PASSWORD"]
    HOM_BASE_API_URL: t.Final[str] = _container_host_url("HOM_BASE_API_URL")
    HOM_BASE_WEBSITE_URL: t.Final[str] = environ["HOM_BASE_WEBSITE_URL"]
    HOM_API_KEY: t.Final[str] = environ["HOM_API_KEY"]
    HOM_GITHUB_REPOSITORIES: t.Final[t.Tuple[str, ...]] = _csv("HOM_GITHUB_REPOSITORIES")
    HOM_GITHUB_APP_ID: t.Final[t.Optional[str]] = environ.get("HOM_GITHUB_APP_ID")
    HOM_GITHUB_PRIVATE_KEY_PATH: t.Final[t.Optional[str]] = environ.get(
        "HOM_GITHUB_PRIVATE_KEY_PATH"
    )

    def __init__(self) -> None:
        raise RuntimeError("Config should not be instantiated.")


@t.final
class Constants:
    __slots__ = ()

    HEADERS: t.Final[t.Dict[str, str]] = {
        "User-Agent": "Helpful Old Man Discord Bot",
        "x-api-key": f"{Config.HOM_API_KEY}",
    }
    ARROW: t.Final[str] = "→"
    PREFIX: t.Final[str] = "!"
    DENIED: t.Final[str] = "❌"
    COMPLETE: t.Final[str] = "✅"
    PEN: t.Final[str] = "📝"
    FOOTER: t.Final[str] = (
        "As a reminder, all moderators and admins in this "
        "server volunteer to assist in their free time. "
        "We appreciate your patience.\u200b\n\u200b"
    )
    BLUE: t.Final[int] = 2719929
    RED: t.Final[int] = 13386306
    GREEN: t.Final[int] = 6608987
    ORANGE: t.Final[int] = 15515476
    COUNTRIES: t.Final[t.Dict[str, str]] = {
        "None": "null",
        "Andorra": "AD",
        "United Arab Emirates": "AE",
        "Afghanistan": "AF",
        "Antigua and Barbuda": "AG",
        "Anguilla": "AI",
        "Albania": "AL",
        "Armenia": "AM",
        "Angola": "AO",
        "Antarctica": "AQ",
        "Argentina": "AR",
        "American Samoa": "AS",
        "Austria": "AT",
        "Australia": "AU",
        "Aruba": "AW",
        "Åland Islands": "AX",
        "Azerbaijan": "AZ",
        "Bosnia and Herzegovina": "BA",
        "Barbados": "BB",
        "Bangladesh": "BD",
        "Belgium": "BE",
        "Burkina Faso": "BF",
        "Bulgaria": "BG",
        "Bahrain": "BH",
        "Burundi": "BI",
        "Benin": "BJ",
        "Saint Barthélemy": "BL",
        "Bermuda": "BM",
        "Brunei Darussalam": "BN",
        "Bolivia": "BO",
        "Bonaire": "BQ",
        "Brazil": "BR",
        "Bahamas": "BS",
        "Bhutan": "BT",
        "Bouvet Island": "BV",
        "Botswana": "BW",
        "Belarus": "BY",
        "Belize": "BZ",
        "Canada": "CA",
        "Cocos (Keeling) Islands": "CC",
        "Congo": "CD",
        "Central African Republic": "CF",
        "Congo": "CG",
        "Switzerland": "CH",
        "Côte d'Ivoire": "CI",
        "Cook Islands": "CK",
        "Chile": "CL",
        "Cameroon": "CM",
        "China": "CN",
        "Colombia": "CO",
        "Costa Rica": "CR",
        "Cuba": "CU",
        "Cabo Verde": "CV",
        "Curaçao": "CW",
        "Christmas Island": "CX",
        "Cyprus": "CY",
        "Czechia": "CZ",
        "Germany": "DE",
        "Djibouti": "DJ",
        "Denmark": "DK",
        "Dominica": "DM",
        "Dominican Republic": "DO",
        "Algeria": "DZ",
        "Ecuador": "EC",
        "Estonia": "EE",
        "Egypt": "EG",
        "Western Sahara": "EH",
        "Eritrea": "ER",
        "Spain": "ES",
        "Ethiopia": "ET",
        "Finland": "FI",
        "Fiji": "FJ",
        "Falkland Islands (Malvinas)": "FK",
        "Micronesia (Federated States of)": "FM",
        "Faroe Islands": "FO",
        "France": "FR",
        "Gabon": "GA",
        "United Kingdom": "GB",
        "England": "GB_ENG",
        "Northern Ireland": "GB_NIR",
        "Scotland": "GB_SCT",
        "Wales": "GB_WLS",
        "Grenada": "GD",
        "Georgia": "GE",
        "French Guiana": "GF",
        "Guernsey": "GG",
        "Ghana": "GH",
        "Gibraltar": "GI",
        "Greenland": "GL",
        "Gambia": "GM",
        "Guinea": "GN",
        "Guadeloupe": "GP",
        "Equatorial Guinea": "GQ",
        "Greece": "GR",
        "South Georgia and the South Sandwich Islands": "GS",
        "Guatemala": "GT",
        "Guam": "GU",
        "Guinea-Bissau": "GW",
        "Guyana": "GY",
        "Hong Kong": "HK",
        "Heard Island and McDonald Islands": "HM",
        "Honduras": "HN",
        "Croatia": "HR",
        "Haiti": "HT",
        "Hungary": "HU",
        "Indonesia": "ID",
        "Ireland": "IE",
        "Israel": "IL",
        "Isle of Man": "IM",
        "India": "IN",
        "British Indian Ocean Territory": "IO",
        "Iraq": "IQ",
        "Iran (Islamic Republic of)": "IR",
        "Iceland": "IS",
        "Italy": "IT",
        "Jersey": "JE",
        "Jamaica": "JM",
        "Jordan": "JO",
        "Japan": "JP",
        "Kenya": "KE",
        "Kyrgyzstan": "KG",
        "Cambodia": "KH",
        "Kiribati": "KI",
        "Comoros": "KM",
        "Saint Kitts and Nevis": "KN",
        "Korea (Democratic People's Republic of)": "KP",
        "Korea": "KR",
        "Kuwait": "KW",
        "Cayman Islands": "KY",
        "Kazakhstan": "KZ",
        "Lao People's Democratic Republic": "LA",
        "Lebanon": "LB",
        "Saint Lucia": "LC",
        "Liechtenstein": "LI",
        "Sri Lanka": "LK",
        "Liberia": "LR",
        "Lesotho": "LS",
        "Lithuania": "LT",
        "Luxembourg": "LU",
        "Latvia": "LV",
        "Libya": "LY",
        "Morocco": "MA",
        "Monaco": "MC",
        "Moldova": "MD",
        "Montenegro": "ME",
        "Saint Martin (French part)": "MF",
        "Madagascar": "MG",
        "Marshall Islands": "MH",
        "North Macedonia": "MK",
        "Mali": "ML",
        "Myanmar": "MM",
        "Mongolia": "MN",
        "Macao": "MO",
        "Northern Mariana Islands": "MP",
        "Martinique": "MQ",
        "Mauritania": "MR",
        "Montserrat": "MS",
        "Malta": "MT",
        "Mauritius": "MU",
        "Maldives": "MV",
        "Malawi": "MW",
        "Mexico": "MX",
        "Malaysia": "MY",
        "Mozambique": "MZ",
        "Namibia": "NA",
        "New Caledonia": "NC",
        "Niger": "NE",
        "Norfolk Island": "NF",
        "Nigeria": "NG",
        "Nicaragua": "NI",
        "Netherlands": "NL",
        "Norway": "NO",
        "Nepal": "NP",
        "Nauru": "NR",
        "Niue": "NU",
        "New Zealand": "NZ",
        "Oman": "OM",
        "Panama": "PA",
        "Peru": "PE",
        "French Polynesia": "PF",
        "Papua New Guinea": "PG",
        "Philippines": "PH",
        "Pakistan": "PK",
        "Poland": "PL",
        "Saint Pierre and Miquelon": "PM",
        "Pitcairn": "PN",
        "Puerto Rico": "PR",
        "Palestine": "PS",
        "Portugal": "PT",
        "Palau": "PW",
        "Paraguay": "PY",
        "Qatar": "QA",
        "Réunion": "RE",
        "Romania": "RO",
        "Serbia": "RS",
        "Russian Federation": "RU",
        "Rwanda": "RW",
        "Saudi Arabia": "SA",
        "Solomon Islands": "SB",
        "Seychelles": "SC",
        "Sudan": "SD",
        "Sweden": "SE",
        "Singapore": "SG",
        "Saint Helena": "SH",
        "Slovenia": "SI",
        "Svalbard and Jan Mayen": "SJ",
        "Slovakia": "SK",
        "Sierra Leone": "SL",
        "San Marino": "SM",
        "Senegal": "SN",
        "Somalia": "SO",
        "Suriname": "SR",
        "South Sudan": "SS",
        "Sao Tome and Principe": "ST",
        "El Salvador": "SV",
        "Sint Maarten (Dutch part)": "SX",
        "Syrian Arab Republic": "SY",
        "Eswatini": "SZ",
        "Turks and Caicos Islands": "TC",
        "Chad": "TD",
        "French Southern Territories": "TF",
        "Togo": "TG",
        "Thailand": "TH",
        "Tajikistan": "TJ",
        "Tokelau": "TK",
        "Timor-Leste": "TL",
        "Turkmenistan": "TM",
        "Tunisia": "TN",
        "Tonga": "TO",
        "Turkey": "TR",
        "Trinidad and Tobago": "TT",
        "Tuvalu": "TV",
        "Taiwan": "TW",
        "Tanzania": "TZ",
        "Ukraine": "UA",
        "Uganda": "UG",
        "United States Minor Outlying Islands": "UM",
        "United States of America": "US",
        "Uruguay": "UY",
        "Uzbekistan": "UZ",
        "Holy See": "VA",
        "Saint Vincent and the Grenadines": "VC",
        "Venezuela (Bolivarian Republic of)": "VE",
        "Virgin Islands (British)": "VG",
        "Virgin Islands (U.S.)": "VI",
        "Viet Nam": "VN",
        "Vanuatu": "VU",
        "Wallis and Futuna": "WF",
        "Samoa": "WS",
        "Yemen": "YE",
        "Mayotte": "YT",
        "South Africa": "ZA",
        "Zambia": "ZM",
        "Zimbabwe": "ZW",
    }

    def __init__(self) -> None:
        raise RuntimeError("Constants should not be instantiated.")
