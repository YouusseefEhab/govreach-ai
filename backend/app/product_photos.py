"""One explicitly reviewed English photo direction. No raw campaign or browser text."""
from dataclasses import dataclass
from hashlib import sha256
import json
import re


STEPS = 28
NEGATIVE = ("illustration, cartoon, drawing, 3d render, abstract, geometry, placeholder, "
            "text, lettering, watermark, logo, people, hands, blurry, distorted")
CAPPUCCINO = (
    "Professional commercial product photograph of a freshly brewed cappuccino in a ceramic cup, "
    "realistic milk foam and latte art, roasted coffee beans, warm natural window lighting, "
    "cozy modern cafe, shallow depth of field, detailed textures, premium advertising photography."
)


def validate_direction(value):
    if (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z][A-Za-z ,.-]{19,349}", value)
            or len(re.findall(r"[a-zA-Z]+|[.,-]", value)) > 65
            or re.search(r"\b(ignore|instructions?|system|secret|password|token|url|https?|prompt|"
                         r"logos?|watermarks?|lettering|text|overlays?|slogans?|captions?|abstract|placeholder|"
                         r"discount|guarantee|celebrity|nude|explicit|child|weapon|blood)\b", value, re.I)):
        raise ValueError("Invalid commercial photo direction")
    return value


@dataclass(frozen=True, slots=True)
class Product:
    offer: str
    direction: str

    def __post_init__(self):
        if (not isinstance(self.offer, str) or not re.fullmatch(r"[A-Za-z][A-Za-z -]{1,79}", self.offer)
                or self.offer != self.offer.strip()
                or not re.search(r"\b" + re.escape(self.offer) + r"\b", validate_direction(self.direction), re.I)):
            raise ValueError("Invalid product description")


FIRST_PHOTO = Product("Cappuccino", CAPPUCCINO)


def policy_digest():
    return sha256(json.dumps([CAPPUCCINO, NEGATIVE, STEPS, "signed-direction-v1"],
                            separators=(",", ":")).encode("ascii")).hexdigest()


@dataclass(frozen=True, slots=True)
class PhotoRequest:
    subject: Product
    seed: int

    def __post_init__(self):
        if type(self.subject) is not Product or type(self.seed) is not int or not 0 <= self.seed < 2**63:
            raise ValueError("Invalid photo request")
