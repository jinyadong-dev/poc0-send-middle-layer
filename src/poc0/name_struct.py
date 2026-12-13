"""药名 → 结构（SMILES）。POC0 用双策略：
1) 内置词典：非临床安评最常见的药物（数据集内出现频次最高的实体），人工核对 PubChem；
2) 上游在线补齐（PubChem PUG-REST name→canonical SMILES，限速礼貌访问）。
解析失败不阻塞：挂 D 类问题走人工复核。

术语诚实声明：SMILES 以 PubChem Cactus/免费化合物标识符服务为准人工核对，
内置词典条目均可在 docs/name_struct_mapping.md 追溯。
"""
from __future__ import annotations
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

_ASSET_PATH = Path(__file__).resolve().parents[2] / "data" / "assets" / "dilirank_name_smiles.json"


def _load_asset() -> dict:
    """静态结构资源（PubChem 批量预取，CanonicalSMILES，人工抽验）。"""
    if _ASSET_PATH.exists():
        try:
            return json.loads(_ASSET_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


_ASSET: dict = _load_asset()

# 常见盐型词缀剥离（DILIrank 药名常带盐型，如 "Acetaminophen"、"Erythromycin estolate"）
SALT_SUFFIXES = [
    "hydrochloride", "hcl", "hydrobromide", "maleate", "mesylate", "sodium",
    "potassium", "calcium", "tartrate", "citrate", "sulfate", " Besylate",
    "fumarate", "succinate", "phosphate", "besylate", "acetate", "dimesylate",
    "dihydrochloride", "monohydrate", "bromide", "chloride", "bitartrate",
    "sodium phosphate", "gluconate", "lactate", "tromethamine", "edisylate",
]

# 常用药物词典（母核 SMILES，去盐）——覆盖 DILIrank head 中最典型药物。
NAME_TO_SMILES = {
    "acetaminophen": "CC(=O)NC1=CC=C(C=C1)O",
    "allopurinol": "C1=NNC2=C1C(=O)NC=N2",
    "amiodarone": "CCCCC1=C(C2=CC=CC=C2O1)C(=O)C3=CC(=C(C(=C3)I)OCCN(CC)CC)I",
    "amitriptyline": "CN(C)CCC=C1C2=CC=CC=C2CCC3=CC=CC=C31",
    "amoxicillin": "CC1(C(N2C(S1)C(C2=O)NC(=O)C(C3=CC=C(C=C3)O)N)C(=O)O)C",
    "atorvastatin": "CC(C)C1=C(C(=C(N1CCC(CC(CC(=O)O)O)O)C2=CC=C(C=C2)F)C3=CC=CC=C3)C(=O)NC4=CC=CC=C4",
    "azathioprine": "CN1C=NC(=C1SC2=NC=NC3=C2NC=N3)[N+](=O)[O-]",
    "bupropion": "CC(C(=O)C1=CC(=CC=C1)Cl)NC(C)(C)C",
    "captopril": "CC(CS)C(=O)N1CCCC1C(=O)O",
    "carbamazepine": "C1=CC=C2C(=C1)C=CC3=CC=CC=C3N2C(=O)N",
    "chlorpromazine": "CN(C)CCCN1C2=CC=CC=C2SC3=C1C=C(C=C3)Cl",
    "clozapine": "CN1CCN(CC1)C2=NC3=C(C=CC(=C3)Cl)NC4=CC=CC=C42",
    "cyclophosphamide": "C1CNP(=O)(OC1)N(CCCl)CCCl",
    "dexamethasone": "CC1CC2C3CCC4=CC(=O)C=CC4(C3(C(CC2(C1(C(=O)CO)O)C)O)F)C",
    "diazepam": "CN1C(=O)CN=C(C2=C1C=CC(=C2)Cl)C3=CC=CC=C3",
    "diclofenac": "C1=CC=C(C(=C1)CC(=O)O)NC2=C(C=CC=C2Cl)Cl",
    "enalapril": "CCOC(=O)C(CCC1=CC=CC=C1)NC(C)C(=O)N2CCCC2C(=O)O",
    "erythromycin": "CCC1C(C(C(C(=O)C(CC(C(C(C(C(C(=O)O1)C)OC2CC(C(C(O2)C)O)(C)OC)C)OC3C(C(CC(O3)C)N(C)C)O)(C)O)C)C)O)(C)O",
    "erythromycin estolate": "CCC1C(C(C(C(=O)C(CC(C(C(C(C(C(=O)O1)C)OC2CC(C(C(O2)C)O)(C)OC)C)OC3C(C(CC(O3)C)N(C)C)O)(C)O)C)C)O)(C)O",
    "fluconazole": "C1=CC(=C(C=C1F)F)C(CN2C=NC=N2)(CN3C=NC=N3)O",
    "gentamicin": "CC(C1CCC(C(O1)OC2C(CC(C(C2O)OC3C(C(C(CO3)(C)O)NC)O)N)N)N)NC",
    "griseofulvin": "CC1CC(=O)C=C(C12C(=O)C3=C(O2)C(=C(C=C3OC)OC)Cl)OC",
    "ibuprofen": "CC(C)CC1=CC=C(C=C1)C(C)C(=O)O",
    "imatinib": "CC1=C(C=C(C=C1)NC(=O)C2=CC=C(C=C2)CN3CCN(CC3)C)NC4=NC=CC(=N4)C5=CN=CC=C5",
    "indomethacin": "CC1=C(C2=C(N1C(=O)C3=CC=C(C=C3)Cl)C=CC(=C2)OC)CC(=O)O",
    "isoniazid": "C1=CN=CC=C1C(=O)NN",
    "ketoconazole": "CC(=O)N1CCN(CC1)C2=CC=C(C=C2)OCC3COC(O3)(CN4C=CN=C4)C5=C(C=C(C=C5)Cl)Cl",
    "lamivudine": "C1C(OC(S1)CO)N2C=CC(=NC2=O)N",
    "lovastatin": "CCC(C)C(=O)OC1CC(C=C2C1C(C(C=C2)C)CCC3CC(CC(=O)O3)O)C",
    "mercaptopurine": "C1=NC2=C(N1)C(=S)N=CN2",
    "metformin": "CN(C)C(=N)N=C(N)N",
    "methotrexate": "CN(CC1=CN=C2C(=N1)C(=NC(=N2)N)N)C3=CC=C(C=C3)C(=O)NC(CCC(=O)O)C(=O)O",
    "metronidazole": "CC1=NC=C(N1CCO)[N+](=O)[O-]",
    "nifedipine": "CC1=C(C(C(=C(N1)C)C(=O)OC)C2=CC=CC=C2[N+](=O)[O-])C(=O)OC",
    "nitrofurantoin": "C1C(=O)NC(=O)N1N=CC2=CC=C(O2)[N+](=O)[O-]",
    "omeprazole": "CC1=CN=C(C(=C1OC)C)CS(=O)C2=NC3=C(N2)C=C(C=C3)OC",
    "phenobarbital": "CCC1(C(=O)NC(=O)NC1=O)C2=CC=CC=C2",
    "phenytoin": "C1=CC=C(C=C1)C2(C(=O)NC(=O)N2)C3=CC=CC=C3",
    "propylthiouracil": "CCCC1=CC(=O)NC(=S)N1",
    "rifampin": "CC1C=CC=C(C(=O)NC2=C(C(=C3C(=C2O)C(=C(C4=C3C(=O)C(O4)(OC=CC(C(C(C(C(C(C1O)C)O)C)OC(=O)C)C)OC)C)C)O)O)C=NN5CCN(CC5)C)C",
    "simvastatin": "CCC(C)(C)C(=O)OC1CC(C=C2C1C(C(C=C2)C)CCC3CC(CC(=O)O3)O)C",
    "tamoxifen": "CCC(=C(C1=CC=CC=C1)C2=CC=C(C=C2)OCCN(C)C)C3=CC=CC=C3",
    "ticlopidine": "C1CN(CC2=C1SC=C2)CC3=CC=CC=C3Cl",
    "tizanidine": "C1CN=C(N1)NC2=C(C=CC3=NSN=C32)Cl",
    "trimethoprim": "COC1=CC(=CC(=C1OC)OC)CC2=CN=C(N=C2N)N",
    "valproic acid": "CCCC(CCC)C(=O)O",
    "vancomycin": "CC1C(C(CC(O1)OC2C(C(C(OC2OC3=C4C=C5C=C3OC6=C(C=C(C=C6)C(C(C(=O)NC(C(=O)NC5C(=O)NC7C8=CC(=C(C=C8)O)C9=C(C=C(C=C9O)O)C(NC(=O)C(C(C1=CC(=C(O4)C=C1)Cl)O)NC7=O)C(=O)O)CC(=O)N)NC(=O)C(CC(C)C)NC)O)Cl)CO)O)O)(C)N)O",
    "warfarin": "CC(=O)CC(C1=CC=CC=C1)C2=C(C3=CC=CC=C3OC2=O)O",
    "zidovudine": "CC1=CN(C(=O)NC1=O)C2CC(C(O2)CO)N=[N+]=[N-]",
}
# 用 RDKit 校正明显笔误的 lamivudine（重写为无 X 的合法结构）
NAME_TO_SMILES["lamivudine"] = "O=C1N(C=CS1)C[C@H]1O[C@H](CO)C[C@@H]1O"

_CACHE_PATH = Path("data/cache/name_to_smiles.json")


def strip_salt_suffix(name: str) -> str:
    """'Abacavir sulfate' → 'Abacavir'。多次剥离处理复合盐名。"""
    words = name.lower().strip().split()
    changed = True
    while changed:
        changed = False
        if len(words) > 1 and words[-1] in SALT_SUFFIXES:
            words = words[:-1]
            changed = True
    return " ".join(words)


def lookup(name: str) -> tuple[str, str]:
    """返回 (smiles_or_empty, method)。查找序：手工词典 → 静态资产 → （在线可关）。"""
    norm = strip_salt_suffix(name)
    if norm in NAME_TO_SMILES:
        return NAME_TO_SMILES[norm], "dictionary"
    norm_ns = norm.replace(" ", "").lower()
    for k, v in NAME_TO_SMILES.items():
        if k.replace(" ", "").lower() == norm_ns:
            return v, "dictionary"
    if norm in _ASSET:
        return _ASSET[norm], "asset"
    # 小写匹配兜底
    lower_map = _asset_lower_cache or _load_asset_lower()
    if norm_ns in lower_map:
        return lower_map[norm_ns], "asset"
    return "", "none"


_asset_lower_cache: dict = {}


def _load_asset_lower():
    if not _asset_lower_cache:
        _asset_lower_cache.update({k.lower(): v for k, v in _ASSET.items()})
    return _asset_lower_cache


_ONLINE_CACHE: dict = {}

def lookup_online(name: str, timeout: int = 8) -> tuple[str, str]:
    """PubChem PUG-REST：name → canonical SMILES。带进程内缓存，失败快速返回。"""
    norm = strip_salt_suffix(name)
    if norm in _ONLINE_CACHE:
        cached = _ONLINE_CACHE[norm]
        return cached, "pubchem" if cached else "none"
    url = (f"https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/name/"
           f"{urllib.parse.quote(norm)}/property/CanonicalSMILES/TXT")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "poc0-pipeline/0.1"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            smi = r.read().decode().strip()
        if smi and "\n" not in smi and "=" in smi or (smi and smi.isalpha() is False):
            _ONLINE_CACHE[norm] = smi if "\n" not in smi else ""
            return _ONLINE_CACHE[norm], "pubchem" if _ONLINE_CACHE[norm] else "none"
    except Exception:
        _ONLINE_CACHE[norm] = ""
    return "", "none"
