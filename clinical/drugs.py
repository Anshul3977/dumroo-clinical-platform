import re

DRUGS = {
    "metformin": ("metformin glucophage riomet fortamet glumetza "
                  "janumet glucovance actoplus synjardy invokamet "
                  "xigduo kombiglyze jentadueto kazano prandimet segluromet trijardy qternmet"),
    "lisinopril": "lisinopril zestril prinivil",
    "atorvastatin": "atorvastatin lipitor",
    "amlodipine": "amlodipine norvasc",
    "insulin glargine": "lantus basaglar toujeo",
    "simvastatin": "simvastatin zocor",
    "losartan": "losartan cozaar",
    "levothyroxine": "levothyroxine synthroid",
    "hydrochlorothiazide": "hydrochlorothiazide microzide",
    "ibuprofen": "ibuprofen advil motrin",
    "acetaminophen": "acetaminophen tylenol paracetamol",
    "insulin lispro": "humalog",
    "epoetin alfa": "epogen procrit",
    "carbamazepine": "tegretol",
    "rosuvastatin": "rosuvastatin crestor",
    "omeprazole": "omeprazole prilosec",
    "pantoprazole": "pantoprazole protonix",
    "clopidogrel": "clopidogrel plavix",
    "apixaban": "apixaban eliquis",
    "warfarin sodium": "warfarin coumadin",
    "sitagliptin": "sitagliptin januvia",
    "empagliflozin": "empagliflozin jardiance",
    "semaglutide": "semaglutide ozempic rybelsus wegovy",
    "glipizide": "glipizide glucotrol",
    "albuterol": "albuterol ventolin proair",
    "furosemide": "furosemide lasix",
}

# Single-ingredient product codes checked against the supplied medication labels.
RXNORM = {
    "860975": "metformin", "308136": "amlodipine", "197361": "amlodipine",
    "314076": "lisinopril", "314077": "lisinopril", "2123111": "albuterol",
    "312961": "simvastatin", "314231": "simvastatin", "979492": "losartan",
    "259255": "atorvastatin",
}
ALIASES = {alias for names in DRUGS.values() for alias in names.split()}
METFORMIN = re.compile(r"\b(?:" + "|".join(DRUGS["metformin"].split()) + r")\b")
NEGATION = re.compile(r"\b(?:non|no|without|not)[\s\[-]+(?:[\w\[\] -]+/\s*\[?)*$")


def generic(description):
    # Repeat until removing formulation details exposes no further aliases.
    while True:
        normalized = _normalize(description)
        if normalized == description:
            return normalized
        description = normalized


def _normalize(description):
    text = " ".join(description.lower().split())
    text = re.sub(r"\bw/o\b", "without", text)
    if any(not NEGATION.search(text[:m.start()]) and not re.match(r"[ -]+free\b", text[m.end():])
           for m in METFORMIN.finditer(text)):
        return "metformin"
    text = re.sub(r"\[[^\]]*\]", "", text).strip() or text.strip("[]")
    text = text.replace("vitamin b 12", "vitamin b12").replace("hydrocholoride", "hydrochloride")
    names = []
    for part in re.split(r"\s*/(?!\s*(?:ml\b|actuat\b|hr\b|h\b|day\b|g\b|kg\b|[0-9]))\s*", text):
        part = re.sub(r"^(?:(?:nda\d+|abuse-deterrent|\d+(?:\.\d+)?\s*"
                      r"(?:hr|actuat|mcg|mg|g|ml))\s+)+", "", part)
        name = re.split(r"\s+(?:\d|oral\b|tablet\b|capsule\b|injection\b|transdermal\b)", part)[0]
        name = re.sub(r" (?:hydrochloride|modified|macrocrystals)$", "", name)
        name = {"losartan potassium": "losartan", "levothyroxine sodium": "levothyroxine"}.get(name, name)
        if name in {"ventolin hfa", "proair hfa", "albuterol hfa"}:
            name = "albuterol"
        if name.endswith((" xr", " er", " xl")) and name[:-3] in ALIASES:
            name = name[:-3]
        for drug, variants in DRUGS.items():
            if name == drug or name in variants.split():
                name = drug
                break
        if name.strip():
            names.append(name.strip())
    return " / ".join(names)
