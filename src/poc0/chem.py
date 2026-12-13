"""结构标准化（X 输入）：SMILES 解析、canonical 化、去盐、InChIKey。"""
from __future__ import annotations
from dataclasses import dataclass
from rdkit import Chem, RDLogger

RDLogger.DisableLog("rdApp.*")


@dataclass
class MolInfo:
    ok: bool
    canonical_smiles: str = ""
    base_smiles: str = ""
    inchikey: str = ""
    mol_weight: float = None
    salt_form: str = ""
    is_salt: bool = False


def standardize(smiles: str) -> MolInfo:
    """解析 SMILES → canonical / 去盐母核 / InChIKey / 分子量 / 盐型。"""
    if not smiles or not isinstance(smiles, str):
        return MolInfo(ok=False)
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return MolInfo(ok=False)
    canonical = Chem.MolToSmiles(mol)
    from rdkit.Chem import rdMolDescriptors
    try:
        mw = rdMolDescriptors.CalcExactMolWt(mol)
    except Exception:
        mw = None
    # 拆分片段（盐/混合物）：取最大有机片段为母核
    frags = Chem.GetMolFrags(mol, asMols=True)
    is_salt = len(frags) > 1
    salt_form = ""
    base_mol = mol
    if is_salt:
        organic = [f for f in frags if any(a.GetAtomicNum() == 6 for a in f.GetAtoms())]
        targets = organic or [frags[0]]
        base_mol = max(targets, key=lambda m: m.GetNumAtoms())
        salt_form = ".".join(sorted(Chem.MolToSmiles(f) for f in frags if f != base_mol))
    base_smiles = Chem.MolToSmiles(base_mol)
    try:
        inchikey = Chem.MolToInchiKey(base_mol) if base_mol else ""
    except Exception:
        inchikey = ""
    return MolInfo(ok=True, canonical_smiles=canonical, base_smiles=base_smiles,
                   inchikey=inchikey, mol_weight=mw, salt_form=salt_form, is_salt=is_salt)
