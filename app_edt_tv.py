# -*- coding: utf-8 -*-
"""
Application d'affichage des emplois du temps sur TV, navigateur et clé USB.
Lancement local : streamlit run app_edt_tv.py
"""
from __future__ import annotations
import io, json, re, unicodedata, html as htmlmod, base64, mimetypes, uuid, hmac, os
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

APP_TITLE = "Plateforme d'affichage des EDT — UDL-SBA"
COLONNES = ["Enseignements", "Code", "Enseignants", "Horaire", "Jours", "Lieu", "Promotion", "Département"]
JOURS_ORDRE = ["Dimanche", "Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi"]
TOUS_JOURS, TOUS_CRENEAUX = "Tous les jours", "Tous les créneaux"
TOUTES_PROMOTIONS, TOUS_DEPARTEMENTS = "Toutes les promotions", "Tous les départements"
TYPES_ENSEIGNEMENT = ["Cours", "TD", "TP", "Atelier"]
CHOIX_TYPES_ENSEIGNEMENT = [
    "Tous les enseignements", "Cours", "TD", "TP", "Atelier",
    "Cours + TD", "TD + TP", "Cours + TP", "Sélection personnalisée",
]

# Rubrique Actualités / Annonces / Avis. Les fichiers restent dans le dossier de l'application.
APP_DIR = Path(__file__).resolve().parent
FICHIER_PUBLICATIONS = APP_DIR / "publications_edt.json"
DOSSIER_MEDIAS_PUBLICATIONS = APP_DIR / "publications_medias"
CATEGORIES_PUBLICATION = ["News / Actualité", "Annonce", "Avis"]
PUBLICS_PUBLICATION = ["Étudiants", "Enseignants", "Étudiants et enseignants"]
EXTENSIONS_PUBLICATION = ["png", "jpg", "jpeg", "webp", "gif", "pdf", "txt", "doc", "docx", "xls", "xlsx", "ppt", "pptx"]
TAILLE_MAX_PIECE_JOINTE = 4 * 1024 * 1024  # 4 Mo par pièce jointe
TAILLE_MAX_MEDIAS_HTML = 8 * 1024 * 1024  # limite d'intégration des pièces jointes dans le HTML autonome

st.set_page_config(page_title=APP_TITLE, page_icon="📺", layout="wide", initial_sidebar_state="expanded")
st.markdown("""
<style>
.block-container {padding-top:1.1rem;padding-bottom:1rem;max-width:1800px}
div[data-testid="stMetric"] {background:#f8fafc;border:1px solid #dbeafe;padding:12px 16px;border-radius:12px}
.tv-intro {background:linear-gradient(120deg,#0f172a,#1d4ed8);color:white;padding:20px 24px;border-radius:16px;margin-bottom:16px}
.tv-intro h1 {color:white;font-size:2rem;margin:0 0 5px 0}
.tv-intro p {color:#dbeafe;margin:0}
</style>
""", unsafe_allow_html=True)

def _sans_accents(value: Any) -> str:
    txt = "" if value is None else str(value).strip()
    txt = unicodedata.normalize("NFKD", txt)
    return "".join(ch for ch in txt if not unicodedata.combining(ch)).lower()

def _normaliser_entete(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _sans_accents(value)).strip()

def _normaliser_horaire(value: Any) -> str:
    txt = "" if value is None else str(value).strip()
    txt = re.sub(r"\s+", " ", txt)
    txt = re.sub(r"\s*[-–—]\s*", " - ", txt)
    txt = re.sub(r"(\d{1,2})\s*h\s*(\d{2})", r"\1h\2", txt, flags=re.I)
    txt = re.sub(r"(\d{1,2})\s*h\b", r"\1h", txt, flags=re.I)
    txt = re.sub(r"(\d{1,2}):(\d{2})", r"\1h\2", txt)
    return txt

def _minutes_debut(value: Any) -> int:
    match = re.search(r"(\d{1,2})\s*h\s*(\d{0,2})", _normaliser_horaire(value), flags=re.I)
    return int(match.group(1))*60 + int(match.group(2) or 0) if match else 10**8

# Classement par heure de début : Matin = 08h00–12h30 ; Après-midi = 12h30–17h00.
# La borne de fin est exclue : une séance commençant à 12h30 appartient à l'après-midi.
PERIODES_HORAIRES = {
    "Matin": (8 * 60, 12 * 60 + 30),
    "Après-midi": (12 * 60 + 30, 17 * 60),
}
CHOIX_PERIODES_HORAIRES = list(PERIODES_HORAIRES)

def _horaire_dans_periode(horaire: Any, periode: str) -> bool:
    limites = PERIODES_HORAIRES.get(periode)
    if limites is None:
        return False
    debut = _minutes_debut(horaire)
    return limites[0] <= debut < limites[1]

def _separer_enseignants(value: Any) -> list[str]:
    """Sépare les enseignants d'une cellule lorsque plusieurs noms sont indiqués."""
    texte = "" if value is None else str(value).strip()
    noms = re.split(r"\s*(?:/|\+)\s*", texte)
    return [re.sub(r"\s+", " ", nom).strip(" .;,") for nom in noms if nom.strip(" .;, +/")]

def _cle_enseignant(value: Any) -> str:
    return _sans_accents(re.sub(r"\s+", " ", "" if value is None else str(value)).strip())

def _jour_index(value: Any) -> int:
    v = _sans_accents(value)
    for i, day in enumerate(JOURS_ORDRE):
        if _sans_accents(day) == v:
            return i
    return 100

def _type_enseignement(ligne: Any) -> str:
    """Détermine le type depuis les préfixes réellement présents dans Code et Enseignements."""
    code = _sans_accents(ligne.get("Code", ""))
    intitule = _sans_accents(ligne.get("Enseignements", ""))
    # Dans le classeur source, les valeurs commencent par TP, TD, Cours ou Atelier.
    # On privilégie le champ Code, puis le préfixe de l'intitulé, pour éviter les faux Cours.
    prefixes = [
        (r"^tp(?:\d+)?(?=$|[\s\-–—_/])", "TP"),
        (r"^td(?:\d+)?(?=$|[\s\-–—_/])", "TD"),
        (r"^cours(?=$|[\s\-–—_/])", "Cours"),
        (r"^atelier(?=$|[\s\-–—_/])", "Atelier"),
    ]
    for valeur in (code, intitule):
        for motif, type_nom in prefixes:
            if re.search(motif, valeur, flags=re.I):
                return type_nom
    # Compatibilité avec d'autres classeurs où le type est indiqué dans le texte.
    texte = f"{code} {intitule}"
    if re.search(r"(?<![a-z0-9])tp\d*(?![a-z0-9])", texte) or re.search(r"travaux pratiques?", texte):
        return "TP"
    if re.search(r"(?<![a-z0-9])td\d*(?![a-z0-9])", texte) or re.search(r"travaux diriges?", texte):
        return "TD"
    if re.search(r"(?<![a-z0-9])atelier(?![a-z0-9])", texte):
        return "Atelier"
    return "Cours"

def _types_a_afficher(choix: str, personnalises: list[str] | None = None) -> list[str]:
    if choix == "Tous les enseignements":
        return TYPES_ENSEIGNEMENT.copy()
    if choix == "Sélection personnalisée":
        return [t for t in TYPES_ENSEIGNEMENT if t in (personnalises or [])]
    if "+" in choix:
        return [t.strip() for t in choix.split("+") if t.strip() in TYPES_ENSEIGNEMENT]
    return [choix] if choix in TYPES_ENSEIGNEMENT else TYPES_ENSEIGNEMENT.copy()

def _nettoyer_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        raise ValueError("Le fichier Excel ne contient aucune ligne de données.")
    alias = {
        "enseignements":"Enseignements", "enseignement":"Enseignements", "matiere":"Enseignements", "intitule":"Enseignements",
        "code":"Code", "type":"Code", "code enseignement":"Code",
        "enseignants":"Enseignants", "enseignant":"Enseignants", "professeur":"Enseignants", "professeurs":"Enseignants",
        "horaire":"Horaire", "creneau":"Horaire", "creneaux horaires":"Horaire",
        "jours":"Jours", "jour":"Jours", "lieu":"Lieu", "salle":"Lieu", "local":"Lieu",
        "promotion":"Promotion", "promotions":"Promotion", "departement":"Département",
        "departement affiliation":"Département",
    }
    df = df.copy()
    df.columns = [alias.get(_normaliser_entete(c), str(c).strip()) for c in df.columns]
    result = pd.DataFrame(index=df.index)
    for col in df.columns:
        if col not in result.columns:
            result[col] = df[col]
        else:
            blank = result[col].isna() | (result[col].astype(str).str.strip() == "")
            result.loc[blank, col] = df.loc[blank, col]
    df = result
    required = ["Enseignements", "Horaire", "Jours", "Promotion"]
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError("Colonnes indispensables introuvables : "+", ".join(missing)+". Colonnes reconnues : "+", ".join(map(str,df.columns)))
    for col in COLONNES:
        if col not in df.columns:
            df[col] = ""
        df[col] = df[col].fillna("").astype(str).str.strip()
    df["Horaire"] = df["Horaire"].map(_normaliser_horaire)
    df = df[df[COLONNES].apply(lambda row:any(str(x).strip() for x in row),axis=1)].copy()
    df["_type_enseignement"] = df.apply(_type_enseignement, axis=1)
    df["_jour_tri"] = df["Jours"].map(_jour_index)
    df["_heure_tri"] = df["Horaire"].map(_minutes_debut)
    df["_promo_tri"] = df["Promotion"].str.casefold()
    df["_ens_tri"] = df["Enseignements"].str.casefold()
    return df.sort_values(["_jour_tri","_heure_tri","_promo_tri","_ens_tri"],kind="stable").reset_index(drop=True)

@st.cache_data(show_spinner=False)
def _charger_excel(data: bytes) -> pd.DataFrame:
    return _nettoyer_dataframe(pd.read_excel(io.BytesIO(data), dtype=str))

def _records(df: pd.DataFrame) -> list[dict]:
    """Sérialise les lignes avec le type calculé côté Python pour assurer des couleurs fiables en HTML."""
    rows = df[COLONNES].fillna("").to_dict(orient="records")
    types = df["_type_enseignement"].tolist() if "_type_enseignement" in df.columns else [
        _type_enseignement(row) for row in rows
    ]
    result = []
    for row, type_nom in zip(rows, types):
        item = {k: (str(v).strip() if v is not None else "") for k, v in row.items()}
        item["TypeEnseignement"] = str(type_nom or "Cours").strip()
        result.append(item)
    return result

def _json_safe(records: list[dict]) -> str:
    return json.dumps(records, ensure_ascii=False, separators=(",",":")).replace("</","<\\/")


def _mot_de_passe_admin_publications() -> str:
    """Mot de passe fourni par Streamlit Secrets ou par variable d'environnement."""
    mot = os.environ.get("PUBLICATION_ADMIN_PASSWORD", "").strip()
    try:
        mot_secret = str(st.secrets.get("PUBLICATION_ADMIN_PASSWORD", "")).strip()
        if mot_secret:
            mot = mot_secret
    except Exception:
        pass
    return mot

def _charger_publications() -> list[dict]:
    """Charge les publications sauvegardées sur le disque de l'application."""
    try:
        if not FICHIER_PUBLICATIONS.exists():
            return []
        contenu = json.loads(FICHIER_PUBLICATIONS.read_text(encoding="utf-8"))
        return contenu if isinstance(contenu, list) else []
    except (OSError, json.JSONDecodeError):
        return []

def _sauvegarder_publications(publications: list[dict]) -> None:
    FICHIER_PUBLICATIONS.parent.mkdir(parents=True, exist_ok=True)
    temporaire = FICHIER_PUBLICATIONS.with_suffix(".json.tmp")
    temporaire.write_text(json.dumps(publications, ensure_ascii=False, indent=2), encoding="utf-8")
    temporaire.replace(FICHIER_PUBLICATIONS)

def _chemin_piece_jointe(publication: dict) -> Path | None:
    relatif = str(publication.get("attachment_path", "")).strip()
    if not relatif:
        return None
    base = APP_DIR.resolve()
    chemin = (APP_DIR / relatif).resolve()
    if chemin == base or base not in chemin.parents:
        return None
    return chemin if chemin.is_file() else None

def _publication_en_cours(publication: dict, aujourd_hui: date | None = None) -> bool:
    if not publication.get("active", True):
        return False
    aujourd_hui = aujourd_hui or date.today()
    fin = str(publication.get("expires_on", "")).strip()
    if fin:
        try:
            if date.fromisoformat(fin) < aujourd_hui:
                return False
        except ValueError:
            pass
    return True

def _publications_pour_html(publications: list[dict]) -> list[dict]:
    """Prépare les annonces actives et intègre les pièces jointes dans le HTML hors ligne."""
    result: list[dict] = []
    poids_integre = 0
    for pub in publications:
        if not _publication_en_cours(pub):
            continue
        item = {
            "category": str(pub.get("category", "Avis")),
            "audience": str(pub.get("audience", "Étudiants et enseignants")),
            "title": str(pub.get("title", "")),
            "body": str(pub.get("body", "")),
            "created_at": str(pub.get("created_at", "")),
            "attachment_name": str(pub.get("attachment_name", "")),
            "attachment_data": "",
            "attachment_mime": str(pub.get("attachment_mime", "application/octet-stream")),
        }
        path = _chemin_piece_jointe(pub)
        if path:
            taille = path.stat().st_size
            if poids_integre + taille <= TAILLE_MAX_MEDIAS_HTML:
                mime = item["attachment_mime"] or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                item["attachment_mime"] = mime
                item["attachment_data"] = "data:" + mime + ";base64," + base64.b64encode(path.read_bytes()).decode("ascii")
                poids_integre += taille
            else:
                item["attachment_name"] = ""  # évite un lien cassé dans le HTML hors ligne
        result.append(item)
    return result

def _page_html(records: list[dict], title: str, subtitle: str, *, filters: bool, speed: int = 24, autoplay: bool = True, layout: str = "Liste défilante", selected_teachers: list[str] | None = None, publications: list[dict] | None = None, auto_daily: bool = False, default_department: str = "ELT") -> str:
    data_js = _json_safe(records)
    news_js = _json_safe(_publications_pour_html(publications or []))
    filter_markup = ""
    if filters:
        filter_markup = """
        <div class="filters">
          <label>Jour<select id="f-day"></select></label>
          <label>Créneau horaire<select id="f-time"></select></label>
          <label>Promotion<select id="f-promo"></select></label>
          <label>Département<select id="f-dept"></select></label>
          <div class="filter-field"><span>Enseignant(s)</span>
            <div class="teacher-picker" id="teacherPicker">
              <button id="teacherToggle" class="picker-toggle" type="button" aria-expanded="false">Tous les enseignants</button>
              <div class="teacher-options" id="teacherOptions" hidden>
                <input id="teacherSearch" type="search" placeholder="Rechercher un enseignant…" aria-label="Rechercher un enseignant">
                <div class="teacher-checkboxes" id="teacherCheckboxes"></div>
                <div class="teacher-actions"><button id="teacherClear" type="button">Effacer</button><span id="teacherCount">Tous les enseignants</span></div>
              </div>
            </div>
          </div>
          <label>Type d'enseignement<select id="f-kind"></select></label>
          <button id="apply">Afficher l'EDT</button>
        </div>"""
    layout_lc = layout.lower()
    initial_layout = "teacher" if layout_lc.startswith("par enseignant") else ("grid" if layout_lc.startswith("grille") else "list")
    controls = """
      <button id="pauseBtn" type="button">⏸ Pause</button>
      <button id="fullscreenBtn" type="button">⛶ Plein écran</button>
      <label class="speed-label">Vitesse <input id="speed" type="range" min="5" max="80" step="5" value="24"></label>
      <label class="view-label">Vue <select id="view"><option value="list">Liste défilante</option><option value="grid">Grille</option><option value="teacher">Par enseignant</option></select></label>
      <label class="news-mode-toggle"><input id="newsFullMode" type="checkbox" checked> Avis en plein écran (automatique)</label>
      <div class="type-legend" aria-label="Légende des couleurs"><span class="legend-item cours"><i class="legend-dot"></i>Cours</span><span class="legend-item td"><i class="legend-dot"></i>TD</span><span class="legend-item tp"><i class="legend-dot"></i>TP</span><span class="legend-item atelier"><i class="legend-dot"></i>Atelier</span></div>"""
    auto_control_markup = ""
    if filters:
        checked = " checked" if auto_daily else ""
        auto_control_markup = f'<label class="auto-toggle"><input id="autoDaily" type="checkbox"{checked}> Automatique : jour du PC · {htmlmod.escape(default_department)} · créneau actuel + suivants · par promotion</label>'
    elif auto_daily:
        auto_control_markup = f'<span class="auto-badge" id="autoStatus">📅 Planning automatique du jour · {htmlmod.escape(default_department)} · créneau actuel + suivants</span>'
    return fr"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="application-name" content="EDT TV UDL-SBA"><title>{htmlmod.escape(title)}</title>
<style>
*{{box-sizing:border-box}} html,body{{margin:0;width:100%;height:100%;font-family:Arial,Helvetica,sans-serif;background:#07111f;color:#f8fafc}}
body{{display:flex;flex-direction:column;overflow:hidden}}
.top{{padding:16px 24px;background:linear-gradient(115deg,#0f172a,#1e40af 70%,#0891b2);display:flex;align-items:center;justify-content:space-between;gap:16px;border-bottom:3px solid #38bdf8}}
.brand h1{{margin:0;font-size:clamp(22px,2.1vw,38px);letter-spacing:.2px}} .brand p{{margin:5px 0 0;color:#dbeafe;font-size:clamp(13px,1vw,18px)}}
.clock{{font-size:clamp(18px,1.8vw,30px);font-weight:800;white-space:nowrap;text-align:right}} .clock small{{display:block;font-size:.55em;color:#dbeafe;margin-top:3px}}
.filters{{display:flex;flex-wrap:wrap;gap:12px;align-items:end;padding:12px 22px;background:#0b1728;border-bottom:1px solid #29405b}}
label,.filter-field{{display:flex;flex-direction:column;gap:5px;color:#bfdbfe;font-size:13px;font-weight:700}} select,button,input{{font:inherit}} select{{min-width:180px;max-width:300px;padding:10px;background:#fff;color:#0f172a;border-radius:8px;border:1px solid #93c5fd}}
button{{background:#0ea5e9;color:#001a2a;border:none;border-radius:8px;padding:10px 14px;font-weight:800;cursor:pointer}} button:hover{{background:#7dd3fc}}
.teacher-picker{{position:relative;min-width:220px;max-width:320px;color:#0f172a;font-weight:400}}
.picker-toggle{{width:100%;min-height:39px;text-align:left;background:#fff;color:#0f172a;border:1px solid #93c5fd;font-weight:600;padding:9px 11px;white-space:normal}}
.teacher-options{{position:absolute;z-index:30;top:calc(100% + 5px);left:0;width:min(360px,85vw);max-height:360px;padding:10px;background:#fff;border:1px solid #93c5fd;border-radius:9px;box-shadow:0 12px 28px #0007;color:#0f172a}}
.teacher-options[hidden]{{display:none}} .teacher-options input[type=search]{{width:100%;padding:8px;border:1px solid #cbd5e1;border-radius:6px;margin-bottom:8px;color:#0f172a;background:#fff}}
.teacher-checkboxes{{max-height:245px;overflow:auto;border-top:1px solid #e2e8f0;border-bottom:1px solid #e2e8f0;padding:5px 0}}
.teacher-option{{display:flex;flex-direction:row;align-items:center;gap:8px;padding:6px 4px;color:#0f172a;font-size:13px;font-weight:500;cursor:pointer}}
.teacher-option input{{flex:0 0 auto}} .teacher-actions{{display:flex;align-items:center;justify-content:space-between;gap:10px;padding-top:8px;color:#334155;font-size:12px}}
.teacher-actions button{{background:#e2e8f0;color:#0f172a;padding:6px 9px;font-size:12px}}
.tools{{display:flex;gap:10px;align-items:center;flex-wrap:wrap;padding:8px 22px;background:#081322;border-bottom:1px solid #263b54}}
.tools button{{padding:7px 11px;font-size:13px}} .speed-label,.view-label{{flex-direction:row;align-items:center}} input[type=range]{{width:120px}}
.type-legend{{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:3px 5px;color:#e2e8f0;font-size:12px;font-weight:800}}
.legend-item{{display:inline-flex;align-items:center;gap:5px;white-space:nowrap}}
.legend-dot{{width:11px;height:11px;border-radius:50%;display:inline-block}}
.legend-item.cours .legend-dot{{background:#60a5fa}} .legend-item.td .legend-dot{{background:#4ade80}} .legend-item.tp .legend-dot{{background:#f87171}} .legend-item.atelier .legend-dot{{background:#c084fc}}
.status{{margin-left:auto;color:#cbd5e1;font-weight:700;font-size:14px}}
.auto-toggle{{display:flex;flex-direction:row;align-items:center;gap:8px;color:#fef3c7;background:#713f12;border:1px solid #fbbf24;border-radius:8px;padding:8px 10px;font-size:12px;font-weight:800}}
 .auto-toggle input{{width:16px;height:16px;accent-color:#f59e0b}}
 .auto-badge{{display:inline-flex;align-items:center;padding:7px 10px;border-radius:8px;background:#713f12;color:#fef3c7;border:1px solid #fbbf24;font-size:12px;font-weight:900}}
.news-panel{{display:flex;align-items:center;gap:18px;flex:0 0 auto;padding:10px 22px;background:linear-gradient(110deg,#422006,#78350f 48%,#1e293b);border-bottom:2px solid #fbbf24;max-height:180px;overflow:hidden}}
.news-panel[hidden]{{display:none}}
.news-copy{{min-width:0;flex:1;overflow:hidden}}
.news-topline{{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:4px}}
.news-category{{display:inline-block;background:#fbbf24;color:#422006;padding:4px 8px;border-radius:5px;font-size:12px;font-weight:900;text-transform:uppercase;letter-spacing:.3px}}
.news-title{{font-size:clamp(16px,1.25vw,24px);font-weight:900;color:#fff;overflow-wrap:anywhere}}
#newsMeta{{font-size:12px;color:#fde68a;margin:3px 0}}
#newsBody{{margin:5px 0 0;color:#fff7ed;font-size:clamp(13px,1vw,18px);white-space:pre-wrap;overflow-wrap:anywhere;max-height:72px;overflow:hidden}}
.news-attachment{{display:inline-block;margin-top:6px;color:#fde68a;font-weight:800;font-size:13px}}
#newsImage{{max-height:90px;max-width:130px;object-fit:contain;border-radius:8px;background:#fff;padding:3px}}
.news-stamp{{flex:0 0 auto;text-align:center;color:#fde68a;font-size:12px;font-weight:900;letter-spacing:1px}}
.news-stamp strong{{display:block;font-size:25px;color:#fff;margin-bottom:4px}}
.news-mode-toggle{{display:flex;flex-direction:row;align-items:center;gap:7px;color:#fef3c7;font-weight:800;font-size:13px;white-space:nowrap}}
.news-mode-toggle input{{width:17px;height:17px;accent-color:#fbbf24}}
.news-fullscreen{{position:fixed;inset:0;z-index:1000;display:flex;flex-direction:column;justify-content:center;align-items:center;text-align:center;padding:5vh 7vw;background:radial-gradient(circle at top right,#92400e,#422006 48%,#07111f 100%);color:#fff;overflow:hidden}}
.news-fullscreen[hidden]{{display:none}}
.news-fullscreen .full-category{{font-size:clamp(24px,2.4vw,42px);font-weight:900;letter-spacing:2px;text-transform:uppercase;color:#fde68a;margin-bottom:2vh}}
.news-fullscreen .full-title{{font-size:clamp(38px,4.5vw,82px);line-height:1.1;font-weight:900;margin:0 0 2vh;max-width:1500px;overflow-wrap:anywhere}}
.news-fullscreen .full-meta{{font-size:clamp(18px,1.5vw,28px);color:#fde68a;margin-bottom:3vh}}
.news-fullscreen .full-body{{font-size:clamp(24px,2.4vw,44px);line-height:1.4;white-space:pre-wrap;overflow-wrap:anywhere;max-width:1500px;max-height:52vh;overflow:auto}}
.news-fullscreen .full-attachment{{margin-top:2vh;font-size:clamp(18px,1.4vw,26px);font-weight:800;color:#fde68a}}
.news-fullscreen img{{max-width:min(55vw,700px);max-height:25vh;object-fit:contain;margin-top:2vh;border-radius:12px;background:#fff;padding:8px}}
.upcoming-panel{{flex:0 0 auto;max-height:280px;overflow:hidden;padding:9px 22px 11px;background:linear-gradient(110deg,#422006,#7c2d12 48%,#1e293b);border-bottom:2px solid #fbbf24}}
.upcoming-panel[hidden]{{display:none}}
.upcoming-head{{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:7px;color:#fff7ed}}
.upcoming-head strong{{font-size:clamp(16px,1.25vw,24px);font-weight:900;color:#fde68a}}
#upcomingMeta{{font-weight:800;color:#fff;font-size:clamp(13px,1vw,18px);margin-left:10px}}
.upcoming-count{{font-size:12px;color:#fde68a;font-weight:900;white-space:nowrap}}
.upcoming-cards{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:7px;max-height:220px;overflow:auto;padding:2px 4px 5px 0}}
.upcoming-cards .card{{padding:8px 10px;border-left-width:5px;border-radius:8px}}
.upcoming-cards .subject{{font-size:clamp(13px,1vw,18px);line-height:1.18;margin-bottom:5px}}
.upcoming-cards .badges{{gap:4px;margin-bottom:5px}}
.upcoming-cards .badge{{font-size:10px;padding:3px 5px}}
.upcoming-cards .details{{grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:4px;font-size:clamp(10px,.75vw,13px)}}
#board{{position:relative;flex:1;overflow-y:auto;overscroll-behavior:contain;padding:20px 22px 34px;scrollbar-color:#38bdf8 #0f172a;scrollbar-width:thin}}
.day-heading{{font-size:clamp(18px,1.5vw,28px);font-weight:900;color:#7dd3fc;border-bottom:1px solid #33506f;padding:0 0 8px;margin:12px 0 14px}}
.hour-heading{{color:#fde68a;font-weight:900;font-size:clamp(15px,1.15vw,22px);margin:18px 0 8px}}

.auto-time-slot{{margin:0 0 26px;padding:0 0 18px;border-bottom:2px solid #294763}}
.auto-time-heading{{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:4px 0 13px;padding:10px 13px;border-radius:10px;background:#12253c;border-left:7px solid #64748b}}
.auto-time-heading .slot-state{{display:inline-block;padding:5px 9px;border-radius:6px;font-size:clamp(11px,.9vw,15px);font-weight:900;letter-spacing:.4px;background:#334155;color:#f8fafc}}
.auto-time-heading .slot-time{{font-size:clamp(18px,1.55vw,29px);font-weight:900;color:#fff}}
.auto-time-heading .slot-count{{margin-left:auto;font-size:clamp(11px,.85vw,14px);font-weight:800;color:#cbd5e1}}
.auto-time-slot.is-current .auto-time-heading{{background:linear-gradient(100deg,#064e3b,#14532d);border-left-color:#4ade80}}
.auto-time-slot.is-current .slot-state{{background:#4ade80;color:#052e16}}
.auto-time-slot.is-next .auto-time-heading{{background:linear-gradient(100deg,#713f12,#422006);border-left-color:#fbbf24}}
.auto-time-slot.is-next .slot-state{{background:#fbbf24;color:#422006}}
.auto-time-slot.is-future .auto-time-heading{{border-left-color:#38bdf8}}
.auto-time-slot.is-future .slot-state{{background:#075985;color:#e0f2fe}}

.cards{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}}
.card{{border:1px solid #344d6c;border-left:7px solid #38bdf8;border-radius:12px;background:linear-gradient(120deg,#102038,#142944);padding:15px 17px;box-shadow:0 5px 15px #0003;break-inside:avoid}}
/* Couleurs distinctes selon le type d'enseignement : Cours bleu, TD vert, TP rouge. */
.card.cours{{border-color:#60a5fa;border-left-color:#93c5fd;background:linear-gradient(120deg,#123d80,#1e40af)}}
.card.td{{border-color:#4ade80;border-left-color:#86efac;background:linear-gradient(120deg,#14532d,#166534)}}
.card.tp{{border-color:#f87171;border-left-color:#fca5a5;background:linear-gradient(120deg,#7f1d1d,#b91c1c)}}
.card.atelier{{border-color:#c084fc;border-left-color:#d8b4fe;background:linear-gradient(120deg,#581c87,#7e22ce)}}
.subject{{font-size:clamp(18px,1.55vw,28px);line-height:1.22;font-weight:900;color:#fff;margin-bottom:10px}}
.badges{{display:flex;flex-wrap:wrap;gap:7px;margin-bottom:9px}} .badge{{border-radius:6px;padding:4px 8px;font-size:12px;font-weight:900;background:#1d4ed8;color:white}}
.badge.tp{{background:#fecaca;color:#7f1d1d}} .badge.td{{background:#bbf7d0;color:#14532d}} .badge.cours{{background:#bfdbfe;color:#1e3a8a}} .badge.atelier{{background:#f3e8ff;color:#581c87}}
.details{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:7px;color:#dbeafe;font-size:clamp(13px,1.05vw,18px)}} .details b{{color:#7dd3fc}}
.grid-table{{width:100%;border-collapse:separate;border-spacing:5px;table-layout:fixed}} .grid-table th{{background:#1e40af;color:white;padding:12px 6px;border-radius:7px;font-size:clamp(14px,1.15vw,20px)}} .grid-table td{{vertical-align:top;background:#0e1d30;border:1px solid #2f4968;border-radius:8px;padding:7px;overflow-wrap:anywhere}}
.grid-item{{background:#142944;border-left:4px solid #38bdf8;padding:8px;margin:5px 0;border-radius:5px;font-size:clamp(12px,.95vw,17px)}}
.grid-item.cours{{background:#1e3a8a;border-left-color:#60a5fa}} .grid-item.td{{background:#14532d;border-left-color:#4ade80}} .grid-item.tp{{background:#7f1d1d;border-left-color:#f87171}} .grid-item.atelier{{background:#581c87;border-left-color:#c084fc}}
.grid-item strong{{display:block;color:white;margin-bottom:4px}} .grid-item small{{color:#f1f5f9}}
.empty{{text-align:center;color:#cbd5e1;padding:60px 20px;font-size:clamp(20px,2vw,32px)}} .foot{{padding:7px 20px;background:#06101d;color:#8fa8c4;font-size:12px;display:flex;justify-content:space-between;gap:12px}}
@media(max-width:800px){{.top{{align-items:flex-start;flex-direction:column}} .clock{{text-align:left}} .filters label{{width:100%}} .filters select{{max-width:none;width:100%}} .status{{margin-left:0}} .grid-table{{table-layout:auto}} .cards{{grid-template-columns:1fr}} .auto-time-heading .slot-count{{margin-left:0}} .upcoming-cards{{grid-template-columns:repeat(2,minmax(0,1fr))}} .upcoming-panel{{padding:8px 12px}} .news-panel{{align-items:flex-start;gap:8px;padding:9px 12px}} .news-stamp{{display:none}} #newsBody{{max-height:60px}}}}

/* TYPOGRAPHIE TV AGRANDIE : priorité à la lecture à distance */
.brand h1 {{font-size:clamp(30px,2.35vw,50px)!important;line-height:1.08;letter-spacing:.4px}}
.brand p {{font-size:clamp(18px,1.3vw,26px)!important;line-height:1.25}}
.clock {{font-size:clamp(30px,2.4vw,48px)!important}}
.status {{font-size:clamp(16px,1.15vw,24px)!important}}
.auto-toggle,.auto-badge {{font-size:clamp(15px,1.05vw,22px)!important;padding:12px 16px}}
#board {{padding:24px 30px 54px}}
.auto-time-slot {{margin-bottom:36px;padding-bottom:24px}}
.auto-time-heading {{gap:16px;margin:7px 0 18px;padding:16px 20px;border-radius:13px}}
.auto-time-heading .slot-state {{font-size:clamp(17px,1.2vw,24px)!important;padding:10px 14px}}
.auto-time-heading .slot-time {{font-size:clamp(28px,2.3vw,46px)!important;line-height:1.1}}
.auto-time-heading .slot-count {{font-size:clamp(16px,1.1vw,22px)!important}}
.cards {{gap:18px}}
.card {{padding:23px 25px;border-left-width:10px;border-radius:14px}}
#board .subject {{font-size:clamp(26px,2.25vw,48px)!important;line-height:1.16;margin-bottom:15px;letter-spacing:.1px}}
#board .badges {{gap:9px;margin-bottom:13px}}
#board .badge {{font-size:clamp(16px,1.05vw,22px)!important;padding:7px 11px;line-height:1.2}}
#board .details {{font-size:clamp(20px,1.48vw,34px)!important;line-height:1.32;gap:11px;grid-template-columns:repeat(auto-fit,minmax(260px,1fr))}}
#board .details b {{font-weight:900}}
.day-heading {{font-size:clamp(26px,2vw,40px)!important;line-height:1.15;padding-bottom:12px}}
.hour-heading {{font-size:clamp(22px,1.65vw,34px)!important}}
.grid-table th {{font-size:clamp(22px,1.65vw,34px)!important;padding:16px 9px}}
.grid-item {{font-size:clamp(18px,1.35vw,29px)!important;padding:12px;margin:8px 0;border-left-width:7px;line-height:1.3}}
.grid-item strong {{font-size:1.1em;line-height:1.2}}
.grid-item small {{font-size:1em;line-height:1.4}}
.empty {{font-size:clamp(28px,2.5vw,48px)!important;line-height:1.25}}
.upcoming-panel {{max-height:340px;padding:14px 24px 16px}}
.upcoming-head strong {{font-size:clamp(22px,1.7vw,34px)!important}}
#upcomingMeta {{font-size:clamp(18px,1.3vw,27px)!important}}
.upcoming-count {{font-size:clamp(16px,1.05vw,22px)!important}}
.upcoming-cards {{gap:10px;max-height:265px}}
.upcoming-cards .card {{padding:12px 14px}}
.upcoming-cards .subject {{font-size:clamp(18px,1.35vw,28px)!important;line-height:1.2}}
.upcoming-cards .badge {{font-size:clamp(14px,.95vw,19px)!important;padding:5px 7px}}
.upcoming-cards .details {{font-size:clamp(15px,1.05vw,22px)!important;grid-template-columns:1fr;line-height:1.3}}
.news-title {{font-size:clamp(22px,1.7vw,34px)!important}}
#newsBody {{font-size:clamp(18px,1.3vw,27px)!important;max-height:110px;line-height:1.3}}
.news-category {{font-size:clamp(15px,1vw,20px)!important;padding:6px 10px}}
@media(max-width:800px) {{
  .brand h1 {{font-size:30px!important}}
  .brand p {{font-size:18px!important}}
  .clock {{font-size:30px!important}}
  #board {{padding:16px 12px 36px}}
  .cards {{grid-template-columns:1fr}}
  #board .subject {{font-size:26px!important}}
  #board .details {{font-size:20px!important;grid-template-columns:1fr}}
  .auto-time-heading .slot-time {{font-size:28px!important}}
  .upcoming-cards {{grid-template-columns:1fr}}
}}

</style></head>
<body>
<header class="top"><div class="brand"><h1>{htmlmod.escape(title)}</h1><p>{htmlmod.escape(subtitle)}</p></div><div class="clock"><span id="clock">--:--:--</span><small id="date"></small></div></header>
{filter_markup}
<div class="tools">{controls}{auto_control_markup}<span class="status" id="status">Chargement des emplois du temps…</span></div>
<section class="news-panel" id="newsPanel" hidden aria-live="polite">
  <div class="news-copy">
    <div class="news-topline"><span class="news-category" id="newsCategory">AVIS</span><strong class="news-title" id="newsTitle"></strong></div>
    <div id="newsMeta"></div><p id="newsBody"></p>
    <a id="newsAttachment" class="news-attachment" hidden target="_blank" rel="noopener noreferrer"></a>
  </div>
  <img id="newsImage" alt="Illustration de l'annonce" hidden>
  <div class="news-stamp"><strong>INFO</strong>ACTUALITÉS<br>ET AVIS</div>
</section>
<section class="upcoming-panel" id="upcomingPanel" hidden aria-live="polite">
  <div class="upcoming-head"><div><strong id="upcomingTitle">⏭ PROCHAIN CRÉNEAU</strong><span id="upcomingMeta"></span></div><span class="upcoming-count" id="upcomingCount"></span></div>
  <div class="upcoming-cards" id="upcomingCards"></div>
</section>
<section class="news-fullscreen" id="newsFullscreen" hidden aria-live="polite">
  <div class="full-category" id="fullNewsCategory">AVIS</div>
  <h2 class="full-title" id="fullNewsTitle"></h2>
  <div class="full-meta" id="fullNewsMeta"></div>
  <div class="full-body" id="fullNewsBody"></div>
  <a class="full-attachment" id="fullNewsAttachment" hidden target="_blank" rel="noopener noreferrer"></a>
  <img id="fullNewsImage" alt="Illustration de la publication" hidden>
</section>
<main id="board" aria-live="polite"></main><footer class="foot"><span>Université Djillali Liabès · Faculté de Génie Électrique</span><span>Affichage TV — actualisé dans cette page</span></footer>
<script>
const DATA={data_js};
const NEWS={news_js};
const DAYS={json.dumps(JOURS_ORDRE, ensure_ascii=False)};
const INITIAL_SPEED={int(speed)};
const PRESELECTED_TEACHERS={json.dumps(selected_teachers or [], ensure_ascii=False)};
const AUTO_DAILY_DEFAULT={str(bool(auto_daily)).lower()};
const DEFAULT_DEPARTMENT={json.dumps(default_department, ensure_ascii=False)};
let autoplay={str(bool(autoplay)).lower()}, stopped=false, lastFrame=0, speed=INITIAL_SPEED;
let autoMode=AUTO_DAILY_DEFAULT, autoDateKey='', autoBaseTimestamp=Date.now(), autoDaySlots=[], autoStartIndex=0, autoRenderedSignature='';
let activeLayout={json.dumps(initial_layout)};
const board=document.getElementById('board'), statusEl=document.getElementById('status');
function esc(s){{return String(s??'').replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));}}
function dayIndex(s){{let n=String(s||'').toLowerCase();return DAYS.findIndex(d=>d.toLowerCase()===n);}}
function timeStart(s){{let m=String(s||'').match(/(\d{{1,2}})\s*h\s*(\d{{0,2}})/i);return m?Number(m[1])*60+Number(m[2]||0):99999;}}
function timeMatches(value,selected){{let t=timeStart(value);if(selected==='Matin')return t>=480&&t<750;if(selected==='Après-midi')return t>=750&&t<1020;return value===selected;}}
function normalizeKey(value){{return String(value||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').replace(/\s+/g,' ').trim().toLocaleLowerCase('fr');}}
function pcDayName(){{return new Intl.DateTimeFormat('fr-FR',{{weekday:'long'}}).format(new Date());}}
function pcDateKey(now){{return `${{now.getFullYear()}}-${{String(now.getMonth()+1).padStart(2,'0')}}-${{String(now.getDate()).padStart(2,'0')}}`;}}
function timeRange(value){{const matches=[...String(value||'').matchAll(/(\d{{1,2}})\s*h\s*(\d{{0,2}})/gi)].map(m=>Number(m[1])*60+Number(m[2]||0));const start=matches.length?matches[0]:timeStart(value);const end=matches.length>1?matches[1]:start+90;return {{start,end}};}}
function teacherNames(value){{return String(value||'').split(/[\/+]/).map(n=>n.replace(/\s+/g,' ').trim().replace(/^[ .;,]+|[ .;,]+$/g,'')).filter(Boolean);}}
function teacherKey(value){{return String(value||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').replace(/\s+/g,' ').trim().toLocaleLowerCase('fr');}}
function natural(a,b){{return String(a).localeCompare(String(b),'fr',{{numeric:true,sensitivity:'base'}});}}
function uniqueSorted(key, order){{let vals=[...new Set(DATA.map(r=>String(r[key]||'').trim()).filter(Boolean))];if(order)vals.sort((a,b)=>timeStart(a)-timeStart(b)||natural(a,b));else if(key==='Jours')vals.sort((a,b)=>(dayIndex(a)+100)-(dayIndex(b)+100)||natural(a,b));else vals.sort(natural);return vals;}}
function fillSelect(id, first, vals){{let el=document.getElementById(id);if(!el)return;el.innerHTML='';let opt=document.createElement('option');opt.value='';opt.textContent=first;el.appendChild(opt);vals.forEach(v=>{{let o=document.createElement('option');o.value=v;o.textContent=v;el.appendChild(o);}});}}
function promotionsForDepartment(dept){{const relevant=DATA.filter(r=>!dept||normalizeKey(r.Département)===normalizeKey(dept));return [...new Set(relevant.map(r=>String(r.Promotion||'').trim()).filter(Boolean))].sort(natural);}}
function kind(r){{const fourni=String(r.TypeEnseignement||'').trim().toLowerCase();if(fourni==='tp')return 'TP';if(fourni==='td')return 'TD';if(fourni==='atelier')return 'Atelier';if(fourni==='cours')return 'Cours';let code=String(r.Code||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').trim().toLowerCase();let titre=String(r.Enseignements||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').trim().toLowerCase();const valeurs=[code,titre];for(const v of valeurs){{if(/^tp(?:\d+)?(?=$|[\s\-_/])/.test(v))return 'TP';if(/^td(?:\d+)?(?=$|[\s\-_/])/.test(v))return 'TD';if(/^atelier(?=$|[\s\-_/])/.test(v))return 'Atelier';if(/^cours(?=$|[\s\-_/])/.test(v))return 'Cours';}}if(/travaux pratiques?/.test(code+' '+titre))return 'TP';if(/travaux diriges?/.test(code+' '+titre))return 'TD';return 'Cours';}}
function card(r){{let k=kind(r).toLowerCase();let typeLabel=k==='cours'?'COURS':k.toUpperCase();return `<article class="card ${{k}}"><div class="subject">${{esc(r.Enseignements||'Enseignement non renseigné')}}</div><div class="badges"><span class="badge ${{k}}">${{typeLabel}}</span><span class="badge">${{esc(r.Code||'Code non renseigné')}}</span><span class="badge">${{esc(r.Horaire||'Horaire non renseigné')}}</span><span class="badge">${{esc(r.Jours||'Jour non renseigné')}}</span></div><div class="details"><span><b>Enseignant(s) :</b> ${{esc(r.Enseignants||'Non renseigné')}}</span><span><b>Lieu :</b> ${{esc(r.Lieu||'Non renseigné')}}</span><span><b>Promotion :</b> ${{esc(r.Promotion||'Non renseignée')}}</span><span><b>Département :</b> ${{esc(r.Département||'Non renseigné')}}</span></div></article>`;}}
function renderList(rows){{if(!rows.length){{board.innerHTML='<div class="empty">Aucun enseignement ne correspond aux filtres sélectionnés.</div>';return;}}let html='',lastDay='';rows.forEach(r=>{{if(r.Jours!==lastDay){{if(lastDay)html+='</div>';lastDay=r.Jours;html+=`<h2 class="day-heading">${{esc(lastDay)}}</h2><div class="cards">`;}}html+=card(r);}});if(lastDay)html+='</div>';board.innerHTML=html;}}
function promotionSorted(rows){{return [...rows].sort((a,b)=>natural(a.Promotion,b.Promotion)||timeStart(a.Horaire)-timeStart(b.Horaire)||natural(a.Enseignements,b.Enseignements)||natural(a.Code,b.Code));}}
function hideUpcomingPanel(){{const panel=document.getElementById('upcomingPanel');if(panel)panel.hidden=true;}}
function renderGrid(rows){{if(!rows.length){{board.innerHTML='<div class="empty">Aucun enseignement ne correspond aux filtres sélectionnés.</div>';return;}}let days=[...new Set(rows.map(r=>r.Jours))].sort((a,b)=>(dayIndex(a)+100)-(dayIndex(b)+100));let hours=[...new Set(rows.map(r=>r.Horaire))].sort((a,b)=>timeStart(a)-timeStart(b)||natural(a,b));let html='<table class="grid-table"><thead><tr><th>Créneau</th>'+days.map(d=>`<th>${{esc(d)}}</th>`).join('')+'</tr></thead><tbody>';hours.forEach(h=>{{html+=`<tr><th>${{esc(h)}}</th>`;days.forEach(d=>{{let cell=rows.filter(r=>r.Horaire===h&&r.Jours===d);html+='<td>'+cell.map(r=>`<div class="grid-item ${{kind(r).toLowerCase()}}"><strong>${{esc(r.Enseignements)}}</strong><small>${{esc(r.Code)}} · ${{esc(r.Promotion)}}<br>${{esc(r.Enseignants)}}<br>${{esc(r.Lieu)}} · ${{esc(r.Département)}}</small></div>`).join('')+'</td>';}});html+='</tr>';}});html+='</tbody></table>';board.innerHTML=html;}}
function getSelectedTeachers(){{let boxes=document.querySelectorAll('#teacherCheckboxes input[type="checkbox"]');if(boxes.length)return [...boxes].filter(b=>b.checked).map(b=>b.value);return PRESELECTED_TEACHERS;}}
function renderTeachers(rows){{let chosen=getSelectedTeachers();if(!chosen.length){{board.innerHTML='<div class="empty">Choisissez un ou plusieurs enseignants dans le filtre « Enseignant(s) ».</div>';return;}}let html='';chosen.forEach(name=>{{let matches=rows.filter(r=>teacherNames(r.Enseignants).some(n=>teacherKey(n)===teacherKey(name)));html+=`<h2 class="day-heading">👤 ${{esc(name)}} <span style="font-size:.7em;color:#bfdbfe">— ${{matches.length}} séance(s)</span></h2>`;if(matches.length){{html+='<div class="cards">'+matches.map(card).join('')+'</div>';}}else{{html+='<div class="empty" style="padding:16px">Aucune séance pour cet enseignant avec les autres filtres.</div>';}}}});board.innerHTML=html;}}
function autoRowsForPcDay(){{const day=normalizeKey(pcDayName());return DATA.filter(r=>normalizeKey(r.Département)===normalizeKey(DEFAULT_DEPARTMENT)&&normalizeKey(r.Jours)===day).sort((a,b)=>timeStart(a.Horaire)-timeStart(b.Horaire)||natural(a.Promotion,b.Promotion)||natural(a.Enseignements,b.Enseignements));}}
function initializeAutoDay(now,rows) {{
  const key=pcDateKey(now);
  if(key!==autoDateKey){{
    autoDateKey=key;
    autoRenderedSignature='';
    autoDaySlots=[...new Set(rows.map(r=>String(r.Horaire||'').trim()).filter(Boolean))].sort((a,b)=>timeStart(a)-timeStart(b)||natural(a,b));
  }}
}}
function renderAutoTimeline(rows,now){{
  const nowSeconds=now.getHours()*3600+now.getMinutes()*60+now.getSeconds()+now.getMilliseconds()/1000;
  const visibleRows=rows.filter(r=>{{
    const range=timeRange(r.Horaire);
    return Number.isFinite(range.start)&&range.start<1440&&Number.isFinite(range.end)&&range.end*60>nowSeconds;
  }});
  const groupsMap=new Map();
  visibleRows.forEach(r=>{{
    const label=String(r.Horaire||'Horaire non renseigné').trim();
    if(!groupsMap.has(label))groupsMap.set(label,[]);
    groupsMap.get(label).push(r);
  }});
  const slots=[...groupsMap.entries()].map(([label,items])=>({{label,range:timeRange(label),items:promotionSorted(items)}}))
    .sort((a,b)=>a.range.start-b.range.start||a.range.end-b.range.end||natural(a.label,b.label));
  const statusFor=slot=>(slot.range.start*60<=nowSeconds&&nowSeconds<slot.range.end*60)?'CURRENT':'FUTURE';
  const signature=pcDateKey(now)+'|'+JSON.stringify(slots.map(slot=>[slot.label,statusFor(slot),slot.items.map(r=>[r.Promotion,r.Code,r.Enseignements,r.Enseignants,r.Lieu])]));
  if(!slots.length){{
    const message=rows.length
      ?'Tous les créneaux du département '+DEFAULT_DEPARTMENT+' sont terminés pour aujourd’hui.'
      :'Aucune séance du département '+DEFAULT_DEPARTMENT+' n’est programmée pour '+pcDayName()+'.';
    if(signature!==autoRenderedSignature){{board.innerHTML='<div class="empty">'+esc(message)+'</div>';board.scrollTop=0;autoRenderedSignature=signature;}}
    return {{slots:[],visibleCount:0,nowSeconds}};
  }}
  if(signature!==autoRenderedSignature){{
    let futureIndex=0;
    const sections=slots.map(slot=>{{
      const state=statusFor(slot);
      let cssState='is-future',stateLabel='À VENIR';
      if(state==='CURRENT'){{cssState='is-current';stateLabel='● EN COURS';}}
      else if(futureIndex++===0){{cssState='is-next';stateLabel='⏭ PROCHAIN CRÉNEAU';}}
      const promoCount=new Set(slot.items.map(r=>String(r.Promotion||'').trim()).filter(Boolean)).size;
      return `<section class="auto-time-slot ${{cssState}}"><div class="auto-time-heading"><span class="slot-state">${{stateLabel}}</span><strong class="slot-time">${{esc(slot.label)}}</strong><span class="slot-count">${{promoCount}} promotion(s) · ${{slot.items.length}} séance(s) · tri par promotion</span></div><div class="cards">${{slot.items.map(card).join('')}}</div></section>`;
    }}).join('');
    board.innerHTML='<div class="auto-timeline">'+sections+'</div>';
    board.scrollTop=0;
    autoRenderedSignature=signature;
  }}
  return {{slots,visibleCount:visibleRows.length,nowSeconds}};
}}
function updateAutoSlotRender(){{
  const now=new Date(),rows=autoRowsForPcDay();
  initializeAutoDay(now,rows);
  hideUpcomingPanel();
  const result=renderAutoTimeline(rows,now);
  const current=result.slots.filter(slot=>slot.range.start*60<=result.nowSeconds&&result.nowSeconds<slot.range.end*60);
  const next=result.slots.find(slot=>slot.range.start*60>result.nowSeconds);
  let positionText='';
  if(current.length)positionText='En cours : '+current.map(slot=>slot.label).join(' / ');
  else if(next)positionText='Prochain : '+next.label;
  else positionText='Journée terminée';
  if(current.length&&next)positionText+=' · ensuite : '+next.label;
  statusEl.textContent='MODE AUTOMATIQUE · DÉPARTEMENT '+DEFAULT_DEPARTMENT+' · '+pcDayName()+' · '+positionText+' · '+result.visibleCount+' séance(s) restantes';
  const stamp=document.getElementById('autoStatus');
  if(stamp)stamp.textContent='📅 '+pcDayName()+' · '+DEFAULT_DEPARTMENT+' · Créneau actuel + tous les suivants';
}}
function disableAutomaticMode(){{const autoEl=document.getElementById('autoDaily');if(autoEl&&autoEl.checked)autoEl.checked=false;autoMode=false;autoRenderedSignature='';hideUpcomingPanel();}}
function kindsForSelection(){{let choice=document.getElementById('f-kind')?.value||'';if(!choice)return ['Cours','TD','TP','Atelier'];if(choice.includes('+'))return choice.split('+').map(x=>x.trim());return [choice];}}
function getFilteredRows(){{let day=document.getElementById('f-day')?.value||'',tm=document.getElementById('f-time')?.value||'',pr=document.getElementById('f-promo')?.value||'',de=document.getElementById('f-dept')?.value||'',types=kindsForSelection(),teachers=getSelectedTeachers(),teacherKeys=teachers.map(teacherKey);return DATA.filter(r=>(!day||r.Jours===day)&&(!tm||timeMatches(r.Horaire,tm))&&(!pr||r.Promotion===pr)&&(!de||r.Département===de)&&(!teacherKeys.length||teacherNames(r.Enseignants).some(n=>teacherKeys.includes(teacherKey(n))))&&types.includes(kind(r))).sort((a,b)=>(dayIndex(a.Jours)+100)-(dayIndex(b.Jours)+100)||timeStart(a.Horaire)-timeStart(b.Horaire)||natural(a.Promotion,b.Promotion)||natural(a.Enseignements,b.Enseignements));}}
function updateRender(){{if(autoMode){{updateAutoSlotRender();return;}}hideUpcomingPanel();let rows=getFilteredRows();if(activeLayout==='grid')renderGrid(rows);else if(activeLayout==='teacher')renderTeachers(rows);else renderList(rows);statusEl.textContent=rows.length.toLocaleString('fr-FR')+' séance(s) affichée(s)';board.scrollTop=0;}}
function syncTeacherPicker(){{let names=getSelectedTeachers(),button=document.getElementById('teacherToggle'),count=document.getElementById('teacherCount');if(button)button.textContent=names.length?`${{names.length}} enseignant(s) sélectionné(s)`:'Tous les enseignants';if(count)count.textContent=names.length?`${{names.length}} sélectionné(s)`:'Tous les enseignants';}}
function initTeacherPicker(){{let host=document.getElementById('teacherCheckboxes');if(!host)return;let names=[...new Set(DATA.flatMap(r=>teacherNames(r.Enseignants)).filter(Boolean))].sort(natural);names.forEach((name,i)=>{{let label=document.createElement('label');label.className='teacher-option';label.dataset.search=teacherKey(name);let box=document.createElement('input');box.type='checkbox';box.value=name;box.id='teacher-option-'+i;box.addEventListener('change',()=>{{disableAutomaticMode();syncTeacherPicker();updateRender();}});let txt=document.createElement('span');txt.textContent=name;label.append(box,txt);host.appendChild(label);}});let toggle=document.getElementById('teacherToggle'),options=document.getElementById('teacherOptions'),search=document.getElementById('teacherSearch');toggle?.addEventListener('click',()=>{{let open=options.hidden;options.hidden=!open;toggle.setAttribute('aria-expanded',String(open));if(open)search?.focus();}});search?.addEventListener('input',()=>{{let q=teacherKey(search.value);host.querySelectorAll('.teacher-option').forEach(el=>{{el.style.display=el.dataset.search.includes(q)?'flex':'none';}});}});document.getElementById('teacherClear')?.addEventListener('click',()=>{{disableAutomaticMode();host.querySelectorAll('input[type="checkbox"]').forEach(b=>b.checked=false);syncTeacherPicker();updateRender();}});document.addEventListener('click',ev=>{{let picker=document.getElementById('teacherPicker');if(picker&&!picker.contains(ev.target)){{options.hidden=true;toggle?.setAttribute('aria-expanded','false');}}}});syncTeacherPicker();}}
function renderNews(index){{let panel=document.getElementById('newsPanel');if(!panel)return;if(!NEWS.length){{panel.hidden=true;return;}}let item=NEWS[index%NEWS.length];panel.hidden=false;document.getElementById('newsCategory').textContent=item.category||'Avis';document.getElementById('newsTitle').textContent=item.title||'Information';document.getElementById('newsMeta').textContent=[item.audience||'Étudiants et enseignants',item.created_at?'Publié le '+item.created_at:''].filter(Boolean).join(' · ');document.getElementById('newsBody').textContent=item.body||'';let link=document.getElementById('newsAttachment'),img=document.getElementById('newsImage');link.hidden=true;link.removeAttribute('href');img.hidden=true;img.removeAttribute('src');if(item.attachment_data&&item.attachment_name){{link.href=item.attachment_data;link.download=item.attachment_name;link.textContent='📎 Ouvrir / télécharger : '+item.attachment_name;link.hidden=false;if(String(item.attachment_mime||'').startsWith('image/')){{img.src=item.attachment_data;img.alt=item.attachment_name;img.hidden=false;}}}}}}
let newsIndex=0;renderNews(newsIndex);if(NEWS.length>1)setInterval(()=>{{newsIndex=(newsIndex+1)%NEWS.length;renderNews(newsIndex);}},14000);
// Mode optionnel : une publication en plein écran, puis retour automatique à l'EDT.
let fullNewsTimer=null, fullNewsShowing=false, fullNewsIndex=0;
const fullNewsToggle=document.getElementById('newsFullMode');
const fullNewsPanel=document.getElementById('newsFullscreen');
function fillFullNews(index){{
  const item=NEWS[index%NEWS.length];
  document.getElementById('fullNewsCategory').textContent=item.category||'Avis';
  document.getElementById('fullNewsTitle').textContent=item.title||'Information';
  document.getElementById('fullNewsMeta').textContent=[item.audience||'Étudiants et enseignants',item.created_at?'Publié le '+item.created_at:''].filter(Boolean).join(' · ');
  document.getElementById('fullNewsBody').textContent=item.body||'';
  const link=document.getElementById('fullNewsAttachment'),img=document.getElementById('fullNewsImage');
  link.hidden=true;link.removeAttribute('href');img.hidden=true;img.removeAttribute('src');
  if(item.attachment_data&&item.attachment_name){{
    link.href=item.attachment_data;link.download=item.attachment_name;link.textContent='📎 Ouvrir / télécharger : '+item.attachment_name;link.hidden=false;
    if(String(item.attachment_mime||'').startsWith('image/')){{img.src=item.attachment_data;img.alt=item.attachment_name;img.hidden=false;}}
  }}
}}
function stopFullNewsCycle(){{
  if(fullNewsTimer){{clearTimeout(fullNewsTimer);fullNewsTimer=null;}}
  fullNewsShowing=false;if(fullNewsPanel)fullNewsPanel.hidden=true;
}}
function scheduleFullNewsCycle(delay){{
  if(fullNewsTimer)clearTimeout(fullNewsTimer);
  fullNewsTimer=setTimeout(()=>{{
    if(!fullNewsToggle||!fullNewsToggle.checked||!NEWS.length){{stopFullNewsCycle();return;}}
    if(!fullNewsShowing){{
      fillFullNews(fullNewsIndex);fullNewsPanel.hidden=false;fullNewsShowing=true;
      fullNewsTimer=setTimeout(()=>{{
        fullNewsPanel.hidden=true;fullNewsShowing=false;fullNewsIndex=(fullNewsIndex+1)%NEWS.length;
        scheduleFullNewsCycle(45000);
      }},12000);
    }}else{{fullNewsPanel.hidden=true;fullNewsShowing=false;scheduleFullNewsCycle(45000);}}
  }},delay);
}}
if(fullNewsToggle){{
  if(NEWS.length){{scheduleFullNewsCycle(15000);}}
  else{{fullNewsToggle.checked=false;fullNewsToggle.disabled=true;fullNewsToggle.parentElement.title='Aucun avis ou annonce actif : mode indisponible';}}
  fullNewsToggle.addEventListener('change',()=>{{
    stopFullNewsCycle();
    if(fullNewsToggle.checked&&NEWS.length)scheduleFullNewsCycle(1000);
  }});
}}
if(document.getElementById('f-day')){{fillSelect('f-day','Tous les jours',uniqueSorted('Jours'));fillSelect('f-time','Tous les créneaux',['Matin','Après-midi',...uniqueSorted('Horaire',true)]);fillSelect('f-dept','Tous les départements',uniqueSorted('Département'));fillSelect('f-kind','Tous les enseignements',['Cours','TD','TP','Atelier','Cours + TD','TD + TP','Cours + TP']);const daySelect=document.getElementById('f-day');const today=normalizeKey(pcDayName());const todayOpt=[...daySelect.options].find(o=>normalizeKey(o.value)===today);if(todayOpt)daySelect.value=todayOpt.value;const deptSelect=document.getElementById('f-dept');const eltOpt=[...deptSelect.options].find(o=>normalizeKey(o.value)===normalizeKey(DEFAULT_DEPARTMENT));if(eltOpt)deptSelect.value=eltOpt.value;const promoSelect=document.getElementById('f-promo');function refreshPromotionOptions(){{const previous=promoSelect.value;const options=promotionsForDepartment(deptSelect.value);fillSelect('f-promo','Toutes les promotions',options);promoSelect.value=options.includes(previous)?previous:'';}}refreshPromotionOptions();deptSelect.addEventListener('change',()=>{{refreshPromotionOptions();disableAutomaticMode();updateRender();}});initTeacherPicker();const autoEl=document.getElementById('autoDaily');if(autoEl){{autoMode=autoEl.checked;autoEl.addEventListener('change',()=>{{autoMode=autoEl.checked;autoDateKey='';autoRenderedSignature='';updateRender();}});}}document.getElementById('apply').addEventListener('click',()=>{{disableAutomaticMode();updateRender();}});['f-day','f-time','f-promo','f-kind'].forEach(id=>document.getElementById(id).addEventListener('change',()=>{{disableAutomaticMode();updateRender();}}));}}
let speedEl=document.getElementById('speed');if(speedEl){{speedEl.value=INITIAL_SPEED;speedEl.addEventListener('input',()=>{{speed=Number(speedEl.value);}});}}
let viewEl=document.getElementById('view');if(viewEl){{viewEl.value=activeLayout;viewEl.addEventListener('change',()=>{{activeLayout=viewEl.value;updateRender();}});}}
let pauseBtn=document.getElementById('pauseBtn');if(pauseBtn)pauseBtn.addEventListener('click',()=>{{stopped=!stopped;pauseBtn.textContent=stopped?'▶ Reprendre':'⏸ Pause';}});
let fsBtn=document.getElementById('fullscreenBtn');if(fsBtn)fsBtn.addEventListener('click',()=>{{if(!document.fullscreenElement)document.documentElement.requestFullscreen?.();else document.exitFullscreen?.();}});
function tickClock(){{const now=new Date();document.getElementById('clock').textContent=now.toLocaleTimeString('fr-FR');document.getElementById('date').textContent=now.toLocaleDateString('fr-FR',{{weekday:'long',year:'numeric',month:'long',day:'numeric'}});}}
setInterval(()=>{{tickClock();if(autoMode)updateAutoSlotRender();}},1000);tickClock();
function scrollFrame(ts){{if(!lastFrame)lastFrame=ts;let dt=Math.min(50,ts-lastFrame);lastFrame=ts;if(autoplay&&!stopped&&board.scrollHeight>board.clientHeight+10){{board.scrollTop+=speed*dt/1000;if(board.scrollTop+board.clientHeight>=board.scrollHeight-2)board.scrollTop=0;}}requestAnimationFrame(scrollFrame);}}
updateRender();requestAnimationFrame(scrollFrame);
</script></body></html>"""


# =============================================================================
# 📅 MODE « PLANNING DE SURVEILLANCE » (examens) — grille colorée par promotion
#    Horaires en vertical, jours en horizontal ; défilement automatique des promotions.
# =============================================================================
SV_PALETTE = [
    ("#DBEAFE", "#1D4ED8"), ("#DCFCE7", "#15803D"), ("#FEF3C7", "#B45309"), ("#FCE7F3", "#BE185D"),
    ("#EDE9FE", "#6D28D9"), ("#CFFAFE", "#0E7490"), ("#FFEDD5", "#C2410C"), ("#E0E7FF", "#4338CA"),
    ("#FEE2E2", "#B91C1C"), ("#ECFCCB", "#4D7C0F"), ("#F1F5F9", "#334155"), ("#FAE8FF", "#A21CAF"),
]
SV_COULEURS_HORAIRES = [
    ("#1D4ED8", "#FFFFFF"), ("#15803D", "#FFFFFF"), ("#B45309", "#FFFFFF"),
    ("#BE185D", "#FFFFFF"), ("#6D28D9", "#FFFFFF"), ("#0E7490", "#FFFFFF"),
]
SV_COLS = ["Promotion", "Matière", "Chargé de matière", "Date", "Jour", "Créneau horaire", "Matière commune avec", "Statut"]
SV_ALIAS = {
    "promotion": "Promotion",
    "matiere": "Matière", "enseignements": "Matière", "enseignement": "Matière",
    "chargedematiere": "Chargé de matière", "charge": "Chargé de matière", "enseignants": "Chargé de matière",
    "enseignant": "Chargé de matière",
    "date": "Date",
    "jour": "Jour", "jours": "Jour",
    "creneauhoraire": "Créneau horaire", "creneau": "Créneau horaire", "horaire": "Créneau horaire", "heure": "Créneau horaire",
    "matierecommuneavec": "Matière commune avec", "communeavec": "Matière commune avec", "communes": "Matière commune avec",
    "statut": "Statut",
}


def _sv_txt(v: Any) -> str:
    if v is None:
        return ""
    try:
        if pd.isna(v):
            return ""
    except Exception:
        pass
    return re.sub(r"\s+", " ", str(v)).strip()


def _sv_norm(v: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", _sans_accents(_sv_txt(v)))


def _sv_cle_nat(v: Any):
    return [int(t) if t.isdigit() else t.casefold() for t in re.split(r"(\d+)", _sv_txt(v))]


def _sv_info_date(txt: Any):
    """(clé de tri ISO, nom du jour, date jj/mm/aaaa)."""
    t = _sv_txt(txt)
    d = None
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", t)
    if m:
        try:
            d = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            d = None
    if d is None:
        m = re.search(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})", t)
        if m:
            try:
                d = datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            except ValueError:
                d = None
    if d is None:
        return "9999-" + _sv_norm(t), t, ""
    return d.strftime("%Y-%m-%d"), ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"][d.weekday()], d.strftime("%d/%m/%Y")


def _sv_plage(creneau: Any):
    h = re.findall(r"(\d{1,2})\s*[hH:]\s*(\d{2})?", _sv_txt(creneau))
    if len(h) >= 2:
        return (int(h[0][0]) * 60 + int(h[0][1] or 0), int(h[1][0]) * 60 + int(h[1][1] or 0))
    if len(h) == 1:
        a = int(h[0][0]) * 60 + int(h[0][1] or 0)
        return (a, a)
    return None



SV_NOUV = {
    "date": "Date", "jour": "Jour", "heure": "Créneau horaire", "heures": "Créneau horaire", "creneau": "Créneau horaire", "creneauhoraire": "Créneau horaire", "horaire": "Créneau horaire",
    "matiere": "Matière", "promotion": "Promotion", "chargedematiere": "Chargé de matière",
    "lieu": "Lieu", "salle": "Lieu", "local": "Lieu", "role": "Rôle", "fonction": "Rôle", "statut": "Statut surveillant",
    "matricule": "Matricule", "surveillant": "Surveillant", "enseignant": "Surveillant", "nom": "Surveillant", "nomprenom": "Surveillant",
}


def _sv_renommer_feuille(d: pd.DataFrame) -> pd.DataFrame:
    ren = {}
    for c in d.columns:
        canon = SV_NOUV.get(_sv_norm(c))
        if canon and canon not in ren.values():
            ren[c] = canon
    return d.rename(columns=ren)


def _sv_lire_feuille(xl: "pd.ExcelFile", nom: str):
    """Lit une feuille en cherchant la ligne d'en-têtes dans les 25 premières lignes (titres éventuels au-dessus)."""
    brut = xl.parse(nom, dtype=str, header=None)
    if brut.empty:
        return None
    for i in range(min(25, len(brut))):
        cols = [SV_NOUV.get(_sv_norm(v)) for v in brut.iloc[i].tolist()]
        if {"Date", "Matière", "Promotion"} <= set(cols) and "Créneau horaire" in cols:
            d = brut.iloc[i + 1:].copy()
            noms, vus = [], set()
            for c, v in zip(cols, brut.iloc[i].tolist()):
                c = c if (c and c not in vus) else "_x" + str(len(noms))
                vus.add(c)
                noms.append(c)
            d.columns = noms
            return d.reset_index(drop=True)
    return None


def _sv_est_format_surveillants(xl: "pd.ExcelFile") -> bool:
    for n in xl.sheet_names:
        try:
            d = _sv_lire_feuille(xl, n)
        except Exception:
            continue
        if d is not None and ("Lieu" in d.columns or "Rôle" in d.columns):
            return True
    return False


def _sv_df_surveillants(xl: "pd.ExcelFile") -> pd.DataFrame:
    """Fusionne les feuilles (une par surveillant) en une ligne par épreuve (date, créneau, matière, promotion).
    Le nom du surveillant est lu dans la colonne Surveillant si elle existe, sinon dans le nom de la feuille."""
    parts = []
    for n in xl.sheet_names:
        d = _sv_lire_feuille(xl, n)
        if d is None:
            continue
        if "Surveillant" not in d.columns:
            d["Surveillant"] = n.strip()
        parts.append(d)
    if not parts:
        raise ValueError("aucune feuille de surveillance reconnue (colonnes Date, Heure, Matière, Promotion, Lieu, Rôle, Statut).")
    df = pd.concat(parts, ignore_index=True)
    for c in ("Date", "Jour", "Créneau horaire", "Matière", "Promotion", "Chargé de matière", "Lieu", "Rôle", "Statut surveillant", "Surveillant"):
        if c not in df.columns:
            df[c] = ""
        df[c] = df[c].map(_sv_txt)
    df = df[(df["Promotion"] != "") & (df["Matière"] != "") & (df["Date"] != "") & (df["Créneau horaire"] != "")]
    df = df.drop_duplicates(["Date", "Créneau horaire", "Matière", "Promotion", "Lieu", "Surveillant"]).reset_index(drop=True)
    groupes: dict = {}
    for _, r in df.iterrows():
        cle = (_sv_info_date(r["Date"])[0], r["Créneau horaire"], _sv_norm(r["Matière"]), _sv_norm(r["Promotion"]))
        groupes.setdefault(cle, []).append(r)
    promos_par_matiere: dict = {}
    for (kd, cr, mat, _p), rs in groupes.items():
        promos_par_matiere.setdefault((kd, cr, mat), []).append(rs[0]["Promotion"])
    lignes = []
    for (kd, cr, mat, pn), rs in groupes.items():
        r0 = rs[0]
        charges = []
        for r in rs:
            if r["Chargé de matière"] and r["Chargé de matière"] not in charges:
                charges.append(r["Chargé de matière"])
        par_lieu: dict = {}
        for r in rs:
            lst = par_lieu.setdefault(r["Lieu"], [])
            p = (r["Surveillant"], r["Rôle"], r["Statut surveillant"])
            if p[0] and p not in lst:
                lst.append(p)
        surv = tuple((lieu, tuple(sorted(pers, key=lambda x: (x[1].casefold(), x[0].casefold()))))
                     for lieu, pers in sorted(par_lieu.items(), key=lambda kv: _sv_cle_nat(kv[0])))
        autres = [p for p in promos_par_matiere[(kd, cr, mat)] if _sv_norm(p) != pn]
        _, jl, _dl = _sv_info_date(r0["Date"])
        lignes.append({
            "Promotion": r0["Promotion"], "Matière": r0["Matière"], "Chargé de matière": " / ".join(charges),
            "Date": r0["Date"], "Jour": r0["Jour"] or jl, "Créneau horaire": cr,
            "Matière commune avec": ", ".join(autres), "Statut": "", "_surv": surv,
        })
    return pd.DataFrame(lignes)


def _sv_fmt_surv(survs) -> list:
    """Lignes d'affichage (lieu, surveillants avec rôle et statut) pour un ou plusieurs groupes."""
    par: dict = {}
    for sv in survs or []:
        for lieu, pers in (sv or ()):
            lst = par.setdefault(lieu, [])
            for p in pers:
                if p not in lst:
                    lst.append(p)
    if not par:
        return []
    lieux = [l for l in par if l]
    multi = len(lieux) > 1
    lignes = []
    for lieu, pers in par.items():
        for nom, role, statut in pers:
            det = " · ".join(x for x in (role.split("-")[0].strip(), statut) if x)
            t = f"{nom} ({det})" if det else nom
            lignes.append("• " + (f"{lieu} : " if multi and lieu else "") + t)
    res = []
    if lieux:
        res.append(("Lieux" if multi else "Lieu", " / ".join(lieux)))
    if lignes:
        res.append(("Surveillants", "\n".join(lignes)))
    return res


def _sv_df_depuis_excel(data: bytes) -> pd.DataFrame:
    """Lit le classeur de programmation des examens (feuille « Planning global » si présente,
    sinon concaténation des feuilles par promotion)."""
    xl = pd.ExcelFile(io.BytesIO(data))
    if _sv_est_format_surveillants(xl):
        return _sv_df_surveillants(xl)
    choix = next((n for n in xl.sheet_names if _sv_norm(n) == "planningglobal"), None)
    if choix:
        df = xl.parse(choix, dtype=str)
    else:
        parts = []
        for n in xl.sheet_names:
            if "commun" in _sv_norm(n):
                continue
            d = xl.parse(n, dtype=str)
            if any(_sv_norm(c) == "promotion" for c in d.columns):
                parts.append(d)
        if not parts:
            raise ValueError("aucune feuille de programmation reconnue (colonnes Promotion, Matière, Date, Créneau horaire). Feuilles lues : "
                             + " | ".join(f"{n} → {list(xl.parse(n, dtype=str, nrows=0).columns)[:10]}" for n in xl.sheet_names[:4]))
        df = pd.concat(parts, ignore_index=True)
    renom = {}
    for c in df.columns:
        canon = SV_ALIAS.get(_sv_norm(c))
        if canon and canon not in renom.values():
            renom[c] = canon
    df = df.rename(columns=renom)
    manquantes = [c for c in ("Promotion", "Matière", "Date", "Créneau horaire") if c not in df.columns]
    if manquantes:
        raise ValueError("colonnes indispensables introuvables : " + ", ".join(manquantes)
                         + ". Colonnes reconnues : " + ", ".join(map(str, df.columns)))
    for c in SV_COLS:
        if c not in df.columns:
            df[c] = ""
    df = df[SV_COLS].copy()
    for c in SV_COLS:
        df[c] = df[c].map(_sv_txt)
    df = df[(df["Promotion"] != "") & (df["Matière"] != "")].reset_index(drop=True)
    return df


def _sv_lignes_programmees(df: pd.DataFrame) -> pd.DataFrame:
    d = df[(df["Date"] != "") & (df["Créneau horaire"] != "")]
    stat = d["Statut"].map(_sv_norm)
    return d[~stat.str.contains("nonprogramm|aprogrammer", regex=True)].reset_index(drop=True)


def _sv_communes(valeur: Any) -> list[str]:
    return [p for p in re.split(r"\s*[,;/]\s*", _sv_txt(valeur)) if p]


def _sv_reference(df: pd.DataFrame):
    jours, slots = {}, set()
    for _, r in df.iterrows():
        cle, jl, dl = _sv_info_date(r["Date"])
        jours[cle] = (jl, dl)
        slots.add(r["Créneau horaire"])
    slots = sorted(slots, key=lambda s: (_sv_plage(s) or (9999, 9999), s))
    return [(k, jours[k][0], jours[k][1]) for k in sorted(jours)], slots


def _sv_grille(df: pd.DataFrame, promos_sel: list[str], portee: str = "tout", promo_unique: str | None = None) -> dict:
    """promo_unique=None : grille globale (une matière commune = un seul bloc) ; sinon grille de la promotion."""
    jours_l, slots = _sv_reference(df)
    cibles = {_sv_norm(promo_unique)} if promo_unique else {_sv_norm(p) for p in promos_sel}
    cells: dict = {}
    couleurs: dict = {}
    lignes = [r for _, r in df.iterrows() if _sv_norm(r["Promotion"]) in cibles]
    est_commune = lambda r: bool(_sv_communes(r["Matière commune avec"]))
    lignes = [r for r in lignes
              if not (portee == "propres" and est_commune(r)) and not (portee == "communes" and not est_commune(r))]
    if promo_unique:
        for r in lignes:
            cle = (_sv_info_date(r["Date"])[0], r["Créneau horaire"])
            rows = [("Chargé de matière", r["Chargé de matière"] or "Non renseigné")]
            if est_commune(r):
                rows.append(("Matière commune avec", ", ".join(_sv_communes(r["Matière commune avec"]))))
            rows += _sv_fmt_surv([r.get("_surv")])
            cells.setdefault(cle, []).append({"titre": r["Matière"], "lignes": rows})
        for lst in cells.values():
            lst.sort(key=lambda b: b["titre"].casefold())
        noms = sorted({b["titre"] for lst in cells.values() for b in lst}, key=str.casefold)
        couleurs = {m: SV_PALETTE[i % len(SV_PALETTE)] for i, m in enumerate(noms)}
        nom, titre, globale = _sv_txt(promo_unique), f"Promotion {promo_unique}", False
    else:
        groupes: dict = {}
        for r in lignes:
            groupes.setdefault((_sv_info_date(r["Date"])[0], r["Créneau horaire"]), []).append(r)
        blocs = []
        for (cle_date, creneau), rs in groupes.items():
            parent = list(range(len(rs)))

            def trouve(i):
                while parent[i] != i:
                    parent[i] = parent[parent[i]]
                    i = parent[i]
                return i

            ens = [{_sv_norm(r["Promotion"])} | {_sv_norm(x) for x in _sv_communes(r["Matière commune avec"])} for r in rs]
            for i in range(len(rs)):
                for j in range(i + 1, len(rs)):
                    if _sv_norm(rs[i]["Promotion"]) in ens[j] or _sv_norm(rs[j]["Promotion"]) in ens[i]:
                        parent[trouve(i)] = trouve(j)
            amas: dict = {}
            for i, r in enumerate(rs):
                amas.setdefault(trouve(i), []).append(r)
            for membres in amas.values():
                promos_b = sorted({m["Promotion"] for m in membres}
                                  | {x for m in membres for x in _sv_communes(m["Matière commune avec"])}, key=_sv_cle_nat)
                extras = _sv_fmt_surv([m.get("_surv") for m in membres])
                matieres, charges = [], []
                for m in membres:
                    if m["Matière"] not in matieres:
                        matieres.append(m["Matière"])
                    ch = m["Chargé de matière"] or "Non renseigné"
                    if ch not in charges:
                        charges.append(ch)
                blocs.append((cle_date, creneau, promos_b, matieres, charges, extras))
        ordre = {p: i for i, p in enumerate(sorted({" / ".join(b[2]) for b in blocs}, key=_sv_cle_nat))}
        for cle_date, creneau, promos_b, matieres, charges, extras in blocs:
            promos_txt = " / ".join(promos_b)
            titre_bloc = f"{' / '.join(matieres)} ({promos_txt})"
            cells.setdefault((cle_date, creneau), []).append({
                "titre": titre_bloc, "lignes": [("Chargé de matière", " / ".join(charges))] + extras, "_promos": promos_txt})
            couleurs[titre_bloc] = SV_PALETTE[ordre[promos_txt] % len(SV_PALETTE)]
        for lst in cells.values():
            lst.sort(key=lambda b: (_sv_cle_nat(b["_promos"]), b["titre"].casefold()))
        nom, titre, globale = "Grille globale", "Grille globale — toutes les promotions", True
    # sérialisation prête pour le HTML (couleurs résolues)
    cells_js = {
        f"{k}|{s}": [{"t": b["titre"], "l": [list(x) for x in b["lignes"]], "c": list(couleurs.get(b["titre"], SV_PALETTE[10]))}
                      for b in lst]
        for (k, s), lst in cells.items()
    }
    return {"name": nom, "title": titre, "global": globale,
            "days": [list(j) for j in jours_l], "slots": slots,
            "slotColors": [list(SV_COULEURS_HORAIRES[i % len(SV_COULEURS_HORAIRES)]) for i in range(len(slots))],
            "cells": cells_js}


def _sv_semaine(k: str) -> str:
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", k)
    if not m:
        return k
    d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return (d - timedelta(days=(d.weekday() + 1) % 7)).isoformat()


def _sv_cles_pages(g: dict) -> set:
    """Listes de jours que l'affichage peut montrer (tout / semaine / jour, avec ou sans jours vides)."""
    full = [d[0] for d in g["days"]]
    non_vides = [d[0] for d in g["days"] if any(g["cells"].get(f"{d[0]}|{s}") for s in g["slots"])]
    out = set()
    for days in (full, non_vides):
        if not days:
            continue
        out.add(tuple(days))
        out.update((d,) for d in days)
        sem: dict = {}
        for d in days:
            sem.setdefault(_sv_semaine(d), []).append(d)
        out.update(tuple(v) for v in sem.values())
    return out


def _sv_qr_texte(g: dict, cles: tuple, limite: int = 700) -> str:
    jours = {d[0]: d for d in g["days"]}
    lignes = []
    for k in cles:
        d = jours.get(k)
        if not d:
            continue
        for sl in g["slots"]:
            for b in g["cells"].get(f"{k}|{sl}", []):
                lieu = next((v for lab, v in b["l"] if lab in ("Lieu", "Lieux")), "")
                lignes.append(f"{d[2][:5]} {sl} {b['t']} {lieu}".strip())
    if not lignes:
        return ""
    txt = g["title"] + "\n"
    for i, l in enumerate(lignes):
        if len(txt) + len(l) + 1 > limite:
            txt += "... (suite : plateforme)"
            break
        txt += l + "\n"
    return txt.strip()


@st.cache_data(show_spinner="Génération des QR codes par page…")
def _sv_qr_pages(grilles_json: str) -> dict:
    """{nom de grille: {'jour1,jour2': data-URI PNG}} — QR en texte brut, lisible sans internet."""
    res: dict = {}
    for g in json.loads(grilles_json):
        qrs = {}
        for cles in _sv_cles_pages(g):
            txt = _sv_qr_texte(g, cles)
            png = _qr_png_texte(txt) if txt else None
            if png:
                qrs[",".join(cles)] = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        res[g["name"]] = qrs
    return res


def _sv_toutes_grilles(df: pd.DataFrame, promos: list[str]) -> dict:
    """Grilles pour les trois filtres de matières : {'tout': [...], 'propres': [...], 'communes': [...]}."""
    res = {}
    for portee in ("tout", "propres", "communes"):
        liste = [_sv_grille(df, promos, portee)] if promos else []
        liste += [_sv_grille(df, promos, portee, promo_unique=p) for p in sorted(promos, key=_sv_cle_nat)]
        res[portee] = [g for g in liste if g["cells"]]
    return res


SV_HTML = r"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>__TITLE__</title>
<style>
*{box-sizing:border-box} html,body{margin:0;width:100%;height:100%;font-family:Arial,Helvetica,sans-serif;background:#07111f;color:#f8fafc}
body{display:flex;flex-direction:column;overflow:hidden}
.top{padding:14px 24px;background:linear-gradient(115deg,#0f172a,#1e40af 70%,#0891b2);display:flex;align-items:center;justify-content:space-between;gap:16px;border-bottom:3px solid #38bdf8}
.brand h1{margin:0;font-size:clamp(26px,2.2vw,46px);line-height:1.1} .brand p{margin:5px 0 0;color:#dbeafe;font-size:clamp(16px,1.2vw,24px)}
.clock{font-size:clamp(26px,2.2vw,44px);font-weight:800;white-space:nowrap;text-align:right} .clock small{display:block;font-size:.5em;color:#dbeafe;margin-top:3px}
.tools{display:flex;gap:10px;align-items:center;flex-wrap:wrap;padding:8px 22px;background:#081322;border-bottom:1px solid #263b54}
.tools label{display:flex;flex-direction:row;align-items:center;gap:6px;color:#bfdbfe;font-size:14px;font-weight:700}
select,button,input{font:inherit} select{min-width:150px;max-width:300px;padding:8px;background:#fff;color:#0f172a;border-radius:8px;border:1px solid #93c5fd}
button{background:#0ea5e9;color:#001a2a;border:none;border-radius:8px;padding:8px 13px;font-weight:800;cursor:pointer;font-size:14px} button:hover{background:#7dd3fc}
input[type=range]{width:120px} input[type=checkbox]{width:17px;height:17px;accent-color:#f59e0b}
.status{margin-left:auto;color:#e2e8f0;font-weight:800;font-size:clamp(15px,1.1vw,22px)}
.progress{height:5px;background:#0b1728;flex:0 0 auto} .progress i{display:block;height:100%;width:0;background:#38bdf8}
.news-panel{display:flex;align-items:center;gap:18px;flex:0 0 auto;padding:9px 22px;background:linear-gradient(110deg,#422006,#78350f 48%,#1e293b);border-bottom:2px solid #fbbf24;max-height:150px;overflow:hidden}
.news-panel[hidden]{display:none} .news-copy{min-width:0;flex:1;overflow:hidden}
.news-category{display:inline-block;background:#fbbf24;color:#422006;padding:4px 9px;border-radius:5px;font-size:clamp(13px,.9vw,18px);font-weight:900;text-transform:uppercase;margin-right:10px}
.news-title{font-size:clamp(18px,1.4vw,30px);font-weight:900;color:#fff}
#newsBody{margin:4px 0 0;color:#fff7ed;font-size:clamp(14px,1.05vw,22px);white-space:pre-wrap;max-height:60px;overflow:hidden}
#newsImage{max-height:90px;max-width:130px;object-fit:contain;border-radius:8px;background:#fff;padding:3px}
#board{position:relative;flex:1;overflow:auto;padding:0 18px 30px;scrollbar-color:#38bdf8 #0f172a;scrollbar-width:thin}
.ptitle{font-size:clamp(24px,2vw,42px);font-weight:900;color:#7dd3fc;margin:0;padding:14px 0 10px 2px}
table.g{--fs:clamp(15px,1.2vw,27px);border-collapse:collapse;width:100%;table-layout:fixed;font-family:Arial,Helvetica,sans-serif;background:#fff}
table.g.big{--fs:clamp(20px,1.7vw,40px)} .plabel{color:#fde68a;font-size:.7em} #goto,#dayPick{max-width:380px} #dayWrap[hidden]{display:none}
body.kiosk .tools,body.kiosk .progress{display:none}
.qrbox{display:flex;flex-direction:row;align-items:flex-start;gap:10px;margin-left:auto;margin-right:18px;background:#fff;color:#0f172a;padding:6px;border-radius:8px;font-size:12px;font-weight:800;text-align:center} .qrbox[hidden]{display:none} .qrbox img{width:clamp(80px,7vw,130px);height:auto;display:block} .qrbox figure{margin:0;text-align:center} .qrbox figure[hidden]{display:none} #pageQr img{width:clamp(130px,11vw,220px)} .qrbox figcaption{font-size:clamp(11px,.9vw,16px);font-weight:800;margin-top:2px}
table.g.mid{--fs:clamp(14px,1.02vw,23px)} table.g.dense{--fs:clamp(12px,.8vw,19px)}
table.g thead th{position:sticky;top:0;z-index:3;box-shadow:0 -12px 0 #07111f}
table.g th{background:#1e3a8a;color:#fff;padding:12px 8px;border:1px solid #1e3a8a;text-align:center;font-size:clamp(17px,1.35vw,30px)}
table.g th small{display:block;font-weight:400;font-size:.78em;margin-top:2px}
table.g td.h{width:11%;text-align:center;font-weight:800;border:1px solid #94a3b8;vertical-align:middle;padding:8px 6px;font-size:clamp(17px,1.3vw,30px)}
table.g td.c{border:1px solid #94a3b8;vertical-align:top;padding:6px;background:#fff}
table.g td.e{border:1px solid #cbd5e1;background:#f8fafc}
.blk{border-radius:7px;padding:7px 10px;margin:0 0 7px 0;color:#0f172a;line-height:1.35;font-size:var(--fs);overflow-wrap:break-word}
.bt{font-weight:800;font-size:1.06em;margin-bottom:2px} .bl span{color:#475569} .bl b{font-weight:700}
.empty{text-align:center;color:#cbd5e1;padding:60px 20px;font-size:clamp(24px,2.2vw,44px)}
.foot{padding:7px 20px;background:#06101d;color:#8fa8c4;font-size:13px;display:flex;justify-content:space-between;gap:12px}
@media(max-width:800px){.top{flex-direction:column;align-items:flex-start} table.g{table-layout:auto;min-width:900px}}
</style></head>
<body>
<header class="top"><div class="brand"><h1>__TITLE__</h1><p id="subtitle">__SUBTITLE__</p></div><div class="qrbox" id="qrbox" hidden></div><div class="clock"><span id="clock">--:--:--</span><small id="date"></small></div></header>
<div class="tools">
  <button id="prevBtn" type="button" title="Promotion précédente">◀</button>
  <button id="pauseBtn" type="button">⏸ Pause</button>
  <button id="nextBtn" type="button" title="Promotion suivante">▶</button>
  <button id="fsBtn" type="button">⛶ Plein écran</button>
  <label>Affichage <select id="view"></select></label>
  <label>Matières <select id="portee"><option value="tout">Toutes (propres + communes)</option><option value="propres">Propres uniquement</option><option value="communes">Communes uniquement</option></select></label>
  <label>Période <select id="period"><option value="all">Toute la durée (début → fin)</option><option value="week">Par semaine</option><option value="day">Par jour</option></select></label>
  <label id="dayWrap" hidden>Jour <select id="dayPick"></select></label>
  <label>Aller à <select id="goto"></select></label>
  <label>Vitesse <input id="speed" type="range" min="10" max="150" step="5"><b id="speedv"></b> px/s</label>
  <label>Pause par page <input id="dur" type="range" min="5" max="90" step="5"><b id="durv"></b> s</label>
  <label><input id="withGlobal" type="checkbox"> Inclure la grille globale</label>
  <label><input id="hideEmpty" type="checkbox"> Masquer jours/horaires vides</label>
  <span class="status" id="status"></span>
</div>
<div class="progress"><i id="bar"></i></div>
<section class="news-panel" id="newsPanel" hidden>
  <div class="news-copy"><span class="news-category" id="newsCategory">AVIS</span><strong class="news-title" id="newsTitle"></strong><p id="newsBody"></p></div>
  <img id="newsImage" alt="" hidden>
</section>
<main id="board" aria-live="polite"></main>
<footer class="foot"><span>Université Djillali Liabès · Faculté de Génie Électrique</span><span>Planning de surveillance des examens</span></footer>
<script>
const GRIDS=__GRIDS__;
const NEWS=__NEWS__;
const OPTS=__OPTS__;
let portee=OPTS.portee, mode='auto', idx=0, elapsed=0, hold=0, phase='top', pos=0, paused=false, last=0, dur=OPTS.dur, speed=OPTS.speed||30;
const board=document.getElementById('board'), statusEl=document.getElementById('status'), bar=document.getElementById('bar');
const $=id=>document.getElementById(id);
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function natural(a,b){return String(a).localeCompare(String(b),'fr',{numeric:true,sensitivity:'base'});}
function fillViews(){
  const names=(GRIDS.tout||[]).map(g=>g.name);
  const sel=$('view'); const prev=sel.value||'auto'; sel.innerHTML='';
  const add=(v,t)=>{const o=document.createElement('option');o.value=v;o.textContent=t;sel.appendChild(o);};
  add('auto','🔄 Défilement automatique des promotions');
  names.forEach(n=>add(n,(n==='Grille globale'?'🌐 ':'🎓 ')+n));
  sel.value=[...sel.options].some(o=>o.value===prev)?prev:'auto'; mode=sel.value;
}
function pageList(){
  const list=GRIDS[portee]||[];
  if(mode==='auto'){return list.filter(g=>!g.global||$('withGlobal').checked);}
  return list.filter(g=>g.name===mode);
}
function weekKey(k){
  const m=/^(\d{4})-(\d{2})-(\d{2})$/.exec(k); if(!m)return k;
  const d=new Date(+m[1],+m[2]-1,+m[3]); d.setDate(d.getDate()-d.getDay()); return String(d.getTime());
}
function pages(){
  const hide=$('hideEmpty').checked, per=$('period').value, out=[];
  pageList().forEach(g=>{
    let days=g.days;
    if(hide)days=days.filter(d=>g.slots.some(s=>(g.cells[d[0]+'|'+s]||[]).length));
    if(!days.length)return;
    if(per==='day'){const one=$('dayPick').value;days.filter(d=>!one||d[0]===one).forEach(d=>out.push({g,days:[d],label:d[1]+' '+d[2]}));}
    else if(per==='week'){
      const grp=new Map();
      days.forEach(d=>{const k=weekKey(d[0]);if(!grp.has(k))grp.set(k,[]);grp.get(k).push(d);});
      [...grp.values()].forEach(ds=>out.push({g,days:ds,label:'Semaine du '+ds[0][2]+' au '+ds[ds.length-1][2]}));
    }else{out.push({g,days,label:'Toute la période · '+days[0][2]+' → '+days[days.length-1][2]});}
  });
  return out;
}
function fillGoto(list){
  const sel=$('goto'); sel.innerHTML='';
  list.forEach((p,i)=>{const o=document.createElement('option');o.value=i;o.textContent=(i+1)+'. '+p.g.name+' · '+p.label;sel.appendChild(o);});
  sel.value=idx;
}
function fillDayPick(){
  const sel=$('dayPick'), prev=sel.value, ref=((GRIDS.tout||[])[0]||{days:[]}).days;
  sel.innerHTML='<option value="">Tous les jours (défilement)</option>';
  ref.forEach(d=>{const o=document.createElement('option');o.value=d[0];o.textContent=d[1]+' '+d[2];sel.appendChild(o);});
  sel.value=[...sel.options].some(o=>o.value===prev)?prev:'';
}
function syncDayWrap(){$('dayWrap').hidden=$('period').value!=='day';}
function resetScroll(){board.scrollTop=0;pos=0;phase='top';hold=0;elapsed=0;}
function render(){
  const list=pages();
  if(!list.length){board.innerHTML='<div class="empty">Aucune épreuve à afficher avec ces choix.</div>';statusEl.textContent='';$('subtitle').textContent='';$('goto').innerHTML='';return;}
  idx=((idx%list.length)+list.length)%list.length;
  const p=list[idx], g=p.g, hide=$('hideEmpty').checked, days=p.days;
  let slotIdx=g.slots.map((s,i)=>i);
  if(hide)slotIdx=slotIdx.filter(i=>days.some(d=>(g.cells[d[0]+'|'+g.slots[i]]||[]).length));
  const cls=days.length>=9?' dense':(days.length>=6?' mid':(days.length<=2?' big':''));
  let h='<h2 class="ptitle">'+esc(g.title)+' <span class="plabel">— '+esc(p.label)+'</span></h2><table class="g'+cls+'"><thead><tr><th style="width:11%">Horaire</th>'+days.map(d=>'<th>'+esc(d[1])+'<small>'+esc(d[2])+'</small></th>').join('')+'</tr></thead><tbody>';
  slotIdx.forEach(i=>{
    const s=g.slots[i], col=g.slotColors[i];
    h+='<tr><td class="h" style="background:'+col[0]+';color:'+col[1]+'">'+esc(s)+'</td>';
    days.forEach(d=>{
      const bl=g.cells[d[0]+'|'+s]||[];
      if(!bl.length){h+='<td class="e"></td>';return;}
      h+='<td class="c">'+bl.map(b=>'<div class="blk" style="background:'+b.c[0]+';border-left:6px solid '+b.c[1]+'"><div class="bt" style="color:'+b.c[1]+'">'+esc(b.t)+'</div>'+b.l.map(x=>'<div class="bl"><span>'+esc(x[0])+' :</span> <b>'+esc(x[1]).replace(/\n/g,'<br>')+'</b></div>').join('')+'</div>').join('')+'</td>';
    });
    h+='</tr>';
  });
  h+='</tbody></table>';
  board.innerHTML=h; resetScroll(); fillGoto(list);
  const pq=(g.qr||{})[days.map(d=>d[0]).join(',')];
  let fig=$('pageQr');
  if(!fig){fig=document.createElement('figure');fig.id='pageQr';fig.innerHTML='<img alt="QR hors connexion"><figcaption></figcaption>';$('qrbox').appendChild(fig);}
  if(pq){fig.querySelector('img').src=pq;fig.querySelector('figcaption').textContent='📴 Sans internet : ce planning';fig.hidden=false;}else{fig.hidden=true;}
  $('qrbox').hidden=!(pq||(OPTS.qr&&OPTS.qr.length));
  $('subtitle').textContent=g.name+' · '+p.label;
  statusEl.textContent=(idx+1)+' / '+list.length+' · '+p.label;
}
function go(delta){idx+=delta;render();}
function advance(){const list=pages();if(list.length>1){idx++;render();}else{resetScroll();}}
function frame(ts){
  if(!last)last=ts; const dt=Math.min(100,ts-last)/1000; last=ts;
  const max=board.scrollHeight-board.clientHeight; let ratio=0;
  if(!paused){
    if(max>4){
      if(phase==='top'){hold+=dt;if(hold>=3){phase='scroll';hold=0;pos=board.scrollTop;}}
      else if(phase==='scroll'){
        if(Math.abs(board.scrollTop-pos)>3)pos=board.scrollTop;
        pos=Math.min(max,pos+speed*dt); board.scrollTop=pos;
        if(pos>=max-1){phase='end';hold=0;}
      }else{hold+=dt;if(hold>=4)advance();}
    }else{elapsed+=dt;if(elapsed>=dur)advance();}
  }
  ratio=max>4?(phase==='end'?1:pos/max):elapsed/dur;
  bar.style.width=Math.min(100,ratio*100)+'%';
  requestAnimationFrame(frame);
}
function tick(){const n=new Date();$('clock').textContent=n.toLocaleTimeString('fr-FR');$('date').textContent=n.toLocaleDateString('fr-FR',{weekday:'long',year:'numeric',month:'long',day:'numeric'});}
$('portee').value=portee; $('dur').value=dur; $('durv').textContent=dur; $('speed').value=speed; $('speedv').textContent=speed; $('period').value=OPTS.period||'all'; $('withGlobal').checked=OPTS.withGlobal; $('hideEmpty').checked=OPTS.hideEmpty;
$('view').addEventListener('change',()=>{mode=$('view').value;idx=0;render();});
$('portee').addEventListener('change',()=>{portee=$('portee').value;idx=0;render();});
$('period').addEventListener('change',()=>{syncDayWrap();idx=0;render();});
$('dayPick').addEventListener('change',()=>{idx=0;render();});
$('goto').addEventListener('change',()=>{idx=Number($('goto').value);render();});
$('dur').addEventListener('input',()=>{dur=Number($('dur').value);$('durv').textContent=dur;});
$('speed').addEventListener('input',()=>{speed=Number($('speed').value);$('speedv').textContent=speed;});
$('withGlobal').addEventListener('change',()=>{idx=0;render();});
$('hideEmpty').addEventListener('change',()=>{render();});
$('prevBtn').addEventListener('click',()=>go(-1)); $('nextBtn').addEventListener('click',()=>go(1));
$('pauseBtn').addEventListener('click',()=>{paused=!paused;$('pauseBtn').textContent=paused?'▶ Reprendre':'⏸ Pause';});
$('fsBtn').addEventListener('click',()=>{if(!document.fullscreenElement)document.documentElement.requestFullscreen?.();else document.exitFullscreen?.();});
document.addEventListener('keydown',e=>{if(e.key==='ArrowRight')go(1);else if(e.key==='ArrowLeft')go(-1);else if(e.key===' '){e.preventDefault();$('pauseBtn').click();}});
function renderNews(i){
  const p=$('newsPanel'); if(!NEWS.length){p.hidden=true;return;}
  const it=NEWS[i%NEWS.length]; p.hidden=false;
  $('newsCategory').textContent=it.category||'Avis'; $('newsTitle').textContent=it.title||'Information'; $('newsBody').textContent=it.body||'';
  const img=$('newsImage'); img.hidden=true; img.removeAttribute('src');
  if(it.attachment_data&&String(it.attachment_mime||'').startsWith('image/')){img.src=it.attachment_data;img.hidden=false;}
}
let ni=0; renderNews(ni); if(NEWS.length>1)setInterval(()=>{ni=(ni+1)%NEWS.length;renderNews(ni);},14000);
let kioskTimer=null;
function setKiosk(on){document.body.classList.toggle('kiosk',on);}
function peekTools(){if(!document.fullscreenElement)return;setKiosk(false);clearTimeout(kioskTimer);kioskTimer=setTimeout(()=>{if(document.fullscreenElement)setKiosk(true);},4000);}
document.addEventListener('fullscreenchange',()=>{clearTimeout(kioskTimer);setKiosk(!!document.fullscreenElement);});
document.addEventListener('mousemove',peekTools);document.addEventListener('touchstart',peekTools);
document.addEventListener('keydown',e=>{if(e.key==='h'||e.key==='H')setKiosk(!document.body.classList.contains('kiosk'));});
if(OPTS.qr&&OPTS.qr.length){$('qrbox').innerHTML=OPTS.qr.map(q=>'<figure><img src="'+q[1]+'" alt="QR"><figcaption>'+esc(q[0])+'</figcaption></figure>').join('');$('qrbox').hidden=false;}
fillViews(); fillDayPick(); syncDayWrap(); setInterval(tick,1000); tick(); render(); requestAnimationFrame(frame);
</script></body></html>"""


def _page_html_surveillance(grilles: dict, title: str, subtitle: str, *, duree: int = 15, portee: str = "tout", periode: str = "all", vitesse: int = 30, qr: list | None = None,
                            avec_globale: bool = False, masquer_vides: bool = False,
                            publications: list[dict] | None = None) -> str:
    opts = {"dur": int(duree), "portee": portee, "period": periode, "speed": int(vitesse), "qr": [list(x) for x in (qr or [])], "withGlobal": bool(avec_globale), "hideEmpty": bool(masquer_vides)}
    return (SV_HTML
            .replace("__TITLE__", htmlmod.escape(title))
            .replace("__SUBTITLE__", htmlmod.escape(subtitle))
            .replace("__GRIDS__", json.dumps(grilles, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/"))
            .replace("__NEWS__", _json_safe(_publications_pour_html(publications or [])))
            .replace("__OPTS__", json.dumps(opts)))



FICHIER_SV_PUBLIE = APP_DIR / "donnees_surveillance_publiees.xlsx"


@st.cache_data(show_spinner=False)
def _sv_df_plat(data: bytes) -> pd.DataFrame:
    """Une ligne par surveillant et par épreuve (pour la recherche personnelle)."""
    xl = pd.ExcelFile(io.BytesIO(data))
    parts = []
    for n in xl.sheet_names:
        d = _sv_lire_feuille(xl, n)
        if d is None:
            continue
        if "Surveillant" not in d.columns:
            d["Surveillant"] = n.strip()
        parts.append(d)
    if not parts:
        raise ValueError("aucune feuille de surveillance reconnue.")
    df = pd.concat(parts, ignore_index=True)
    for c in ("Date", "Jour", "Créneau horaire", "Matière", "Promotion", "Chargé de matière", "Lieu", "Rôle",
              "Statut surveillant", "Surveillant", "Matricule"):
        if c not in df.columns:
            df[c] = ""
        df[c] = df[c].map(_sv_txt)
    df = df[(df["Surveillant"] != "") & (df["Matière"] != "") & (df["Date"] != "")].copy()
    infos = df["Date"].map(_sv_info_date)
    df["_cle"] = infos.map(lambda x: x[0])
    df["Date"] = [x[2] or d for x, d in zip(infos, df["Date"])]
    df["Jour"] = [j or x[1] for j, x in zip(df["Jour"], infos)]
    df["_h"] = df["Créneau horaire"].map(lambda c: (_sv_plage(c) or (9999, 9999))[0])
    df["_nom"] = df["Surveillant"].map(_sv_norm)
    df["_mat"] = df["Matricule"].map(_sv_norm)
    df = df.drop_duplicates(["Surveillant", "_cle", "Créneau horaire", "Matière", "Promotion", "Lieu"])
    return df.sort_values(["_cle", "_h", "Matière"]).reset_index(drop=True)


def _sv_rechercher(df: pd.DataFrame, requete: str, jour_cle: str = "", lieu: str = "") -> pd.DataFrame:
    """Nom (mots dans n'importe quel ordre, sans accents ni casse) ou matricule exact."""
    mots = [m for m in re.split(r"\s+", _sans_accents(requete).strip()) if m]
    q_mat = _sv_norm(requete)
    if not mots:
        return df.iloc[0:0]
    noms_sans = df["Surveillant"].map(_sans_accents)
    ok = pd.Series(True, index=df.index)
    for m in mots:
        ok &= noms_sans.str.contains(re.escape(m), regex=True)
    ok |= (df["_mat"] == q_mat) & (q_mat != "")
    res = df[ok]
    if jour_cle:
        res = res[res["_cle"] == jour_cle]
    if lieu:
        res = res[res["Lieu"] == lieu]
    return res


def _sv_rechercher_charge(df: pd.DataFrame, requete: str, jour_cle: str = "", lieu: str = "") -> pd.DataFrame:
    """Lignes dont le chargé de matière correspond au nom saisi (mots dans n'importe quel ordre)."""
    mots = [m for m in re.split(r"\s+", _sans_accents(requete).strip()) if m]
    if not mots:
        return df.iloc[0:0]
    noms = df["Chargé de matière"].map(_sans_accents)
    ok = df["Chargé de matière"] != ""
    for m in mots:
        ok &= noms.str.contains(re.escape(m), regex=True)
    res = df[ok]
    if jour_cle:
        res = res[res["_cle"] == jour_cle]
    if lieu:
        res = res[res["Lieu"] == lieu]
    return res


def _sv_publier_donnees(data: bytes) -> None:
    """Copie le fichier courant pour que la page QR (sur téléphone) puisse l'utiliser."""
    try:
        if _sv_est_format_surveillants(pd.ExcelFile(io.BytesIO(data))):
            if not FICHIER_SV_PUBLIE.exists() or FICHIER_SV_PUBLIE.read_bytes() != data:
                FICHIER_SV_PUBLIE.write_bytes(data)
    except Exception:
        pass


def _qr_png(url: str):
    try:
        import qrcode
    except ImportError:
        return None
    buf = io.BytesIO()
    qrcode.make(url, box_size=8, border=2).save(buf, format="PNG")
    return buf.getvalue()


FICHIER_ET_PUBLIE = APP_DIR / "donnees_etudiants_publiees.xlsx"
ET_ALIAS = {
    "matricule": "Matricule", "nmatricule": "Matricule", "numerodematricule": "Matricule",
    "nom": "Nom", "nomprenom": "Nom", "nometprenom": "Nom", "etudiant": "Nom", "prenom": "Prénom",
    "promotion": "Promotion", "niveau": "Promotion", "groupe": "Groupe", "section": "Section",
    "lieu": "Lieu", "salle": "Lieu", "amphi": "Lieu", "localdexamen": "Lieu", "localexamen": "Lieu", "local": "Lieu",
    "sousgroupe": "Sous-groupe", "sg": "Sous-groupe",
}


ET_HTML = r"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Mes examens</title>
<style>
body{margin:0;font-family:Arial,Helvetica,sans-serif;background:#0f172a;color:#f8fafc;padding:16px;max-width:680px;margin:auto}
h1{font-size:22px} input{width:100%;padding:14px;font-size:18px;border-radius:10px;border:1px solid #93c5fd;box-sizing:border-box}
button{width:100%;margin-top:10px;padding:14px;font-size:18px;font-weight:800;border:none;border-radius:10px;background:#0ea5e9;color:#001a2a}
.tabs{display:flex;gap:8px}.tabs button{margin:0;background:#334155;color:#fff;font-size:16px}.tabs button.on{background:#0ea5e9;color:#001a2a}
.card{background:#1e3a8a;border-radius:12px;padding:12px 14px;margin:10px 0;border-left:6px solid #38bdf8}
.card b{display:block;font-size:18px}.me{background:#14532d;border-radius:12px;padding:12px 14px;margin:12px 0}.small{color:#cbd5e1;font-size:13px}
.sec{display:none}.sec.on{display:block}#save{background:#334155;color:#fff;font-size:14px}
</style></head><body>
<h1>🔎 Mes examens</h1><p class="small">Fonctionne sans connexion une fois cette page enregistrée. __TITRE__</p>
<div class="tabs"><button id="t1" class="on">🎓 Étudiant</button><button id="t2">🧑‍🏫 Enseignant</button></div>
<div class="sec on" id="s1"><input id="m" inputmode="numeric" placeholder="Votre matricule" autocomplete="off"><button id="go">Voir mes examens</button><div id="out"></div></div>
<div class="sec" id="s2"><input id="q" placeholder="Votre nom (ex. BENSENADA)" autocomplete="off"><button id="go2">Voir mes surveillances</button><div id="out2"></div></div>
<button id="save">💾 Enregistrer cette page sur le téléphone (usage hors connexion)</button>
<script>
const D=__DATA__;
const P=__PROFS__;
const C=__CHARGE__;
__SHA__
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function nrm(s){return String(s||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase();}
const out=document.getElementById('out'),out2=document.getElementById('out2');
function decNom(hex,m){
  if(!hex)return '';const n=hex.length/2,o=new Uint8Array(n);let ks='';
  for(let i=0;i<n;i++){if(i%32===0)ks=sha256(m+':k:'+(i/32));o[i]=parseInt(hex.substr(2*i,2),16)^parseInt(ks.substr((i%32)*2,2),16);}
  return new TextDecoder().decode(o);
}
function show(mat){
  const nm=String(mat).toLowerCase().replace(/[^a-z0-9]/g,'');
  const key=sha256(nm);
  const s=D.s[key];
  if(!s){out.innerHTML='<div class="card">Matricule introuvable.</div>';return false;}
  const p=D.p[s[0]];
  const nom=decNom(s[3],nm);
  out.innerHTML='<div class="me">'+(nom?'👤 <b>'+esc(nom)+'</b><br>':'')+'🎓 '+esc(p.n)+(s[1]?' · '+esc(s[1]):'')+(s[2]?'<br>📍 Votre salle : '+esc(s[2]):'')+'</div>'+
    p.e.map(r=>'<div class="card"><b>📅 '+esc(r[0])+' '+esc(r[1])+' — 🕒 '+esc(r[2])+'</b>📘 '+esc(r[3])+'<br><b>📍 '+esc(s[2]||r[4]||'Lieu non affecté')+'</b></div>').join('');
  try{localStorage.setItem('exam_mat',mat);}catch(e){}
  return true;
}
function showProf(q){
  const toks=nrm(q).split(/\s+/).filter(Boolean);
  const hit=n=>toks.length&&toks.every(t=>nrm(n).includes(t));
  const rows=P.filter(r=>hit(r[0])), rc=C.filter(r=>hit(r[0]));
  if(!rows.length&&!rc.length){out2.innerHTML='<div class="card">Aucune information trouvée.</div>';return;}
  let h='';
  const by={};rows.forEach(r=>{(by[r[0]]=by[r[0]]||[]).push(r);});
  h+=Object.keys(by).sort().map(n=>'<div class="me">👤 '+esc(n)+' — '+by[n].length+' surveillance(s)</div>'+by[n].map(r=>
    '<div class="card"><b>📅 '+esc(r[1])+' '+esc(r[2])+' — 🕒 '+esc(r[3])+'</b>📘 '+esc(r[4])+' · 🎓 '+esc(r[5])+'<br><b>📍 '+esc(r[6]||'Lieu non renseigné')+'</b>'+(r[7]?'🛡️ '+esc(r[7])+'<br>':'')+(r[8]?'<span class="small">Chargé de matière : '+esc(r[8])+'</span>':'')+'</div>').join('')).join('');
  const bc={};rc.forEach(r=>{(bc[r[0]]=bc[r[0]]||[]).push(r);});
  h+=Object.keys(bc).sort().map(n=>'<div class="me">👨‍🏫 '+esc(n)+' — chargé(e) de '+bc[n].length+' matière(s)</div>'+bc[n].map(r=>
    '<div class="card"><b>📅 '+esc(r[1])+' '+esc(r[2])+' — 🕒 '+esc(r[3])+'</b>📘 '+esc(r[4])+' · 🎓 '+esc(r[5])+'<br><b>📍 '+esc(r[6]||'Lieu non renseigné')+'</b><span class="small">'+esc(r[7])+' surveillant(s)</span></div>').join('')).join('');
  out2.innerHTML=h;
  try{localStorage.setItem('exam_nom',q);}catch(e){}
}
function tab(n){['1','2'].forEach(i=>{document.getElementById('s'+i).classList.toggle('on',i==n);document.getElementById('t'+i).classList.toggle('on',i==n);});}
document.getElementById('t1').onclick=()=>tab(1);document.getElementById('t2').onclick=()=>tab(2);
document.getElementById('go').onclick=()=>{const v=document.getElementById('m').value.trim();if(v)show(v);};
document.getElementById('go2').onclick=()=>{const v=document.getElementById('q').value.trim();if(v)showProf(v);};
document.getElementById('m').addEventListener('keydown',e=>{if(e.key==='Enter')document.getElementById('go').click();});
document.getElementById('q').addEventListener('keydown',e=>{if(e.key==='Enter')document.getElementById('go2').click();});
document.getElementById('save').onclick=()=>{const b=new Blob(['<!doctype html>'+document.documentElement.outerHTML],{type:'text/html'});const a=document.createElement('a');a.href=URL.createObjectURL(b);a.download='mes_examens.html';document.body.appendChild(a);a.click();a.remove();};
try{const m=localStorage.getItem('exam_mat');if(m){document.getElementById('m').value=m;show(m);}const n=localStorage.getItem('exam_nom');if(n){document.getElementById('q').value=n;}}catch(e){}
</script></body></html>"""


ET_MOTS_LISTE = {"liste", "generale", "generales", "etudiants", "etudiant", "promotion", "promo", "des", "de", "la", "les", "d"}
ET_SHA_JS = r"""function sha256(msg){
  const bytes=new TextEncoder().encode(msg),K=[],H=[];let n=2,c=0;
  const isP=x=>{for(let i=2;i*i<=x;i++)if(x%i===0)return false;return true;};
  while(c<64){if(isP(n)){if(c<8)H[c]=((Math.pow(n,.5)%1)*4294967296)|0;K[c]=((Math.pow(n,1/3)%1)*4294967296)|0;c++;}n++;}
  const len=bytes.length,total=(((len+8)>>6)+1)*64,buf=new Uint8Array(total);buf.set(bytes);buf[len]=0x80;
  const dv=new DataView(buf.buffer);dv.setUint32(total-4,(len*8)>>>0);dv.setUint32(total-8,Math.floor(len*8/4294967296));
  let h=H.slice();const W=new Int32Array(64);
  for(let off=0;off<total;off+=64){
    for(let i=0;i<16;i++)W[i]=dv.getInt32(off+i*4);
    for(let i=16;i<64;i++){const a=W[i-15],b=W[i-2];const s0=((a>>>7)|(a<<25))^((a>>>18)|(a<<14))^(a>>>3);const s1=((b>>>17)|(b<<15))^((b>>>19)|(b<<13))^(b>>>10);W[i]=(W[i-16]+s0+W[i-7]+s1)|0;}
    let [a,b,c2,d,e,f,g,hh]=h;
    for(let i=0;i<64;i++){const S1=((e>>>6)|(e<<26))^((e>>>11)|(e<<21))^((e>>>25)|(e<<7));const ch=(e&f)^(~e&g);const t1=(hh+S1+ch+K[i]+W[i])|0;const S0=((a>>>2)|(a<<30))^((a>>>13)|(a<<19))^((a>>>22)|(a<<10));const mj=(a&b)^(a&c2)^(b&c2);const t2=(S0+mj)|0;hh=g;g=f;f=e;e=(d+t1)|0;d=c2;c2=b;b=a;a=(t1+t2)|0;}
    h=[(h[0]+a)|0,(h[1]+b)|0,(h[2]+c2)|0,(h[3]+d)|0,(h[4]+e)|0,(h[5]+f)|0,(h[6]+g)|0,(h[7]+hh)|0];
  }
  return h.map(x=>(x>>>0).toString(16).padStart(8,'0')).join('');
}"""


def _et_promo_depuis_feuille(nom: str) -> str:
    """« Liste générale ING1 » -> « ING1 »."""
    mots = [m for m in re.split(r"[\s_\-–—.:]+", str(nom).strip()) if m and _sv_norm(m) not in ET_MOTS_LISTE]
    return " ".join(mots) or str(nom).strip()


def _et_promo_planning(df: pd.DataFrame, promo: str) -> str:
    """Promotion du planning qui correspond à celle de l'étudiant (exacte, contenue, ou mêmes caractères)."""
    planning = sorted({p for p in df["Promotion"] if p}, key=len, reverse=True)
    n = _sv_norm(promo)
    for p in planning:
        if _sv_norm(p) == n:
            return p
    for p in planning:
        if _sv_norm(p) and _sv_norm(p) in n:
            return p
    for p in planning:
        if n and n in _sv_norm(p):
            return p
    cle = lambda x: "".join(sorted(_sv_norm(x)))
    for p in planning:
        if cle(p) == cle(promo):
            return p
    return ""


def _et_payload(nom: str, mat: str, promo: str, groupe: str, ex: pd.DataFrame, lieu_perso: str = "") -> str:
    """Texte lisible par n'importe quel lecteur de QR code, sans connexion."""
    lignes = ["MES EXAMENS", f"{nom} - Mat. {mat}", " ".join(x for x in (promo, groupe) if x)]
    if lieu_perso:
        lignes.append(f"Salle: {lieu_perso}")
    for _, r in ex.iterrows():
        lieu = lieu_perso or "/".join(r["Lieux"]) or "lieu a definir"
        lignes.append(f"{r['Date'][:5]} {r['Jour'][:3]} {r['Créneau horaire']} | {r['Matière']} | {lieu}")
    txt = ""
    for l in lignes:
        if len(txt) + len(l) + 1 > 1700:
            break
        txt += l + "\n"
    return txt.strip()


def _qr_png_texte(texte: str):
    try:
        import qrcode
        from qrcode.constants import ERROR_CORRECT_L
    except ImportError:
        return None
    q = qrcode.QRCode(error_correction=ERROR_CORRECT_L, box_size=5, border=2)
    q.add_data(texte)
    q.make(fit=True)
    buf = io.BytesIO()
    q.make_image().save(buf, format="PNG")
    return buf.getvalue()


def _ens_payload(nom: str, df: pd.DataFrame) -> str:
    """Texte brut (lisible sans connexion) : surveillances + matières dont l'enseignant est chargé."""
    lignes = ["MES EXAMENS (ENSEIGNANT)", nom]
    for _, r in df[df["Surveillant"] == nom].iterrows():
        role = r["Rôle"].split("-")[0].strip()
        lignes.append(f"SURV {r['Date'][:5]} {r['Jour'][:3]} {r['Créneau horaire']} | {r['Matière']} {r['Promotion']} | {r['Lieu']} {role}".strip())
    dc = df[df["Chargé de matière"] == nom].drop_duplicates(["_cle", "Créneau horaire", "Matière", "Promotion"])
    for _, r in dc.iterrows():
        lignes.append(f"CHARGE {r['Date'][:5]} {r['Jour'][:3]} {r['Créneau horaire']} | {r['Matière']} {r['Promotion']}")
    txt = ""
    for l in lignes:
        if len(txt) + len(l) + 1 > 1700:
            break
        txt += l + "\n"
    return txt.strip()


def _et_exports_hors_ligne(liste, df_plat: pd.DataFrame, titre: str, avec_qr: bool = True):
    """(html hors ligne étudiants + enseignants, zip de QR personnels).
    Étudiants : clés = empreintes SHA-256 des matricules (aucun nom). Enseignants : planning de surveillance."""
    import hashlib, zipfile
    promos: dict = {}
    idx: dict = {}
    etu: dict = {}
    zbuf = io.BytesIO()
    cache: dict = {}
    with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as z:
        for _, e in (liste.iterrows() if liste is not None else []):
            cle_p = e["Promotion"]
            if cle_p not in cache:
                cache[cle_p] = _et_examens(df_plat, _et_promo_planning(df_plat, cle_p) or cle_p)
            ex = cache[cle_p]
            if cle_p not in idx:
                idx[cle_p] = len(promos)
                promos[len(promos)] = {"n": cle_p, "e": [[r["Jour"], r["Date"], r["Créneau horaire"], r["Matière"], " / ".join(r["Lieux"])] for _, r in ex.iterrows()]}
            grp = " ".join(x for x in (e["Groupe"], e["Sous-groupe"]) if x)
            nom_etu = (str(e["Nom"]) + " " + str(e["Prénom"])).strip().encode("utf-8")
            masque = b"".join(hashlib.sha256(f"{e['_mat']}:k:{i}".encode()).digest() for i in range(len(nom_etu) // 32 + 1))
            nom_hex = bytes(a ^ b for a, b in zip(nom_etu, masque)).hex()
            etu[hashlib.sha256(e["_mat"].encode()).hexdigest()] = [idx[cle_p], grp, e["Lieu"], nom_hex]
            if avec_qr and not ex.empty:
                png = _qr_png_texte(_et_payload((e["Nom"] + " " + e["Prénom"]).strip() or e["Matricule"], e["Matricule"], cle_p, grp, ex, e["Lieu"]))
                if png:
                    z.writestr(f"{re.sub(r'[^A-Za-z0-9]+', '_', cle_p)}/{e['Matricule']}.png", png)
    if avec_qr:
        noms_ens = sorted({x for x in df_plat["Surveillant"] if x} | {x for x in df_plat["Chargé de matière"] if x}, key=str.casefold)
        with zipfile.ZipFile(zbuf, "a", zipfile.ZIP_DEFLATED) as z2:
            for nom in noms_ens:
                png = _qr_png_texte(_ens_payload(nom, df_plat))
                if png:
                    z2.writestr(f"enseignants/{re.sub(r'[^A-Za-z0-9]+', '_', nom)}.png", png)
    profs = [[r["Surveillant"], r["Jour"], r["Date"], r["Créneau horaire"], r["Matière"], r["Promotion"], r["Lieu"],
              " · ".join(x for x in (r["Rôle"].split("-")[0].strip(), r["Statut surveillant"]) if x), r["Chargé de matière"]]
             for _, r in df_plat.iterrows()]
    charges = []
    dcg = df_plat[df_plat["Chargé de matière"] != ""]
    for (c, _k, cr, mat, pr), gg in dcg.groupby(["Chargé de matière", "_cle", "Créneau horaire", "Matière", "Promotion"], sort=True):
        charges.append([c, gg["Jour"].iloc[0], gg["Date"].iloc[0], cr, mat, pr,
                        " / ".join(sorted({x for x in gg["Lieu"] if x}, key=_sv_cle_nat)), int(gg["Surveillant"].nunique())])
    sj = lambda o: json.dumps(o, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = (ET_HTML.replace("__TITRE__", htmlmod.escape(titre)).replace("__SHA__", ET_SHA_JS)
            .replace("__PROFS__", sj(profs)).replace("__CHARGE__", sj(charges)).replace("__DATA__", sj({"p": [promos[i] for i in range(len(promos))], "s": etu})))
    return html, zbuf.getvalue()


@st.cache_data(show_spinner=False)
def _html_hl_depuis(data_sv: bytes, data_et) -> str:
    liste = _et_df(data_et) if data_et else None
    return _et_exports_hors_ligne(liste, _sv_df_plat(data_sv), "Faculté de génie électrique - UDL-SBA", avec_qr=False)[0]


def _afficher_page_hors_ligne() -> None:
    """Ouvre directement la page « hors connexion » dans le navigateur (sans téléchargement)."""
    st.markdown("<style>[data-testid='stSidebar'],[data-testid='stHeader'],footer{display:none!important}"
                ".block-container{padding:0!important;max-width:100%!important}"
                "iframe{height:100dvh!important;border:0}</style>", unsafe_allow_html=True)
    if not FICHIER_SV_PUBLIE.exists():
        st.warning("Aucun planning n'est encore publié. Contactez l'administration.")
        return
    try:
        html = _html_hl_depuis(FICHIER_SV_PUBLIE.read_bytes(), FICHIER_ET_PUBLIE.read_bytes() if FICHIER_ET_PUBLIE.exists() else None)
    except Exception as exc:
        st.error(f"Page indisponible : {exc}")
        return
    components.html(html, height=900, scrolling=True)


STATIC_DIR = APP_DIR / "static"
NOM_HL = "mes_examens_hors_ligne.html"
CONFIG_QR = APP_DIR / "config_qr.json"


def _qr_config_lire() -> dict:
    try:
        return json.loads(CONFIG_QR.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _qr_config_ecrire(d: dict) -> None:
    try:
        CONFIG_QR.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _assurer_static() -> bool:
    """Active enableStaticServing ; True si le fichier de config vient d'être créé/modifié (redémarrage requis)."""
    cfg = APP_DIR / ".streamlit" / "config.toml"
    try:
        if not cfg.exists():
            cfg.parent.mkdir(exist_ok=True)
            cfg.write_text("[server]\nenableStaticServing = true\n", encoding="utf-8")
            return True
        txt = cfg.read_text(encoding="utf-8")
        if "enableStaticServing" not in txt:
            cfg.write_text(txt.rstrip() + "\n\n[server]\nenableStaticServing = true\n", encoding="utf-8")
            return True
    except OSError:
        pass
    return False


@st.cache_data(show_spinner=False)
def _et_df(data: bytes) -> pd.DataFrame:
    """Liste des étudiants : Matricule + Promotion (Nom, Prénom, Groupe, Lieu facultatifs). Toutes feuilles."""
    xl = pd.ExcelFile(io.BytesIO(data))
    parts = []
    for n in xl.sheet_names:
        brut = xl.parse(n, dtype=str, header=None)
        for i in range(min(25, len(brut))):
            cols = [ET_ALIAS.get(_sv_norm(v)) for v in brut.iloc[i].tolist()]
            if "Matricule" in cols:
                noms, vus = [], set()
                for c in cols:
                    c = c if (c and c not in vus) else "_x" + str(len(noms))
                    vus.add(c)
                    noms.append(c)
                d = brut.iloc[i + 1:].copy()
                d.columns = noms
                if "Promotion" not in d.columns:
                    d["Promotion"] = _et_promo_depuis_feuille(n)
                parts.append(d)
                break
    if not parts:
        raise ValueError("colonne Matricule introuvable dans les feuilles.")
    df = pd.concat(parts, ignore_index=True)
    for c in ("Matricule", "Nom", "Prénom", "Promotion", "Groupe", "Sous-groupe", "Section", "Lieu"):
        if c not in df.columns:
            df[c] = ""
        df[c] = df[c].map(_sv_txt)
    df["Matricule"] = df["Matricule"].str.replace(r"\.0$", "", regex=True)
    df["_mat"] = df["Matricule"].map(_sv_norm)
    return df[df["_mat"] != ""].drop_duplicates("_mat").reset_index(drop=True)


def _et_examens(df: pd.DataFrame, promotion: str) -> pd.DataFrame:
    """Examens d'une promotion : une ligne par (date, créneau, matière) avec tous les lieux."""
    p = _et_promo_planning(df, promotion)
    d = df[df["Promotion"] == p] if p else df.iloc[0:0]
    if d.empty:
        return d
    lignes = []
    for (cle, h, cr, mat), g in d.groupby(["_cle", "_h", "Créneau horaire", "Matière"], sort=True):
        lignes.append({"_cle": cle, "Jour": g["Jour"].iloc[0], "Date": g["Date"].iloc[0], "Créneau horaire": cr, "Matière": mat,
                       "Chargé de matière": " / ".join(dict.fromkeys(x for x in g["Chargé de matière"] if x)),
                       "Lieux": sorted({x for x in g["Lieu"] if x}, key=_sv_cle_nat)})
    return pd.DataFrame(lignes)


def _carte_examen(r, lieu_perso: str = "") -> None:
    with st.container(border=True):
        st.markdown(f"**📅 {r['Jour']} {r['Date']} — 🕒 {r['Créneau horaire']}**")
        st.markdown(f"**📘 {r['Matière']}**")
        lieux = lieu_perso or " / ".join(r["Lieux"]) or "Lieu non encore affecté"
        st.markdown(f"**📍 {lieux}**")
        if r["Chargé de matière"]:
            st.caption(f"Chargé de matière : {r['Chargé de matière']}")


def _ui_etudiant(df: pd.DataFrame) -> None:
    liste = None
    if FICHIER_ET_PUBLIE.exists():
        try:
            liste = _et_df(FICHIER_ET_PUBLIE.read_bytes())
        except Exception as exc:
            st.error(f"Liste des étudiants illisible : {exc}")
    if liste is not None:
        with st.form("et_recherche"):
            mat = st.text_input("Votre matricule", placeholder="Ex. 202031012345")
            go = st.form_submit_button("Voir mes examens", type="primary", use_container_width=True)
        if not (go or mat.strip()):
            return
        trouve = liste[liste["_mat"] == _sv_norm(mat)]
        if trouve.empty:
            st.warning("Matricule introuvable. Vérifiez la saisie ou voyez l'administration.")
            return
        e = trouve.iloc[0]
        promo = e["Promotion"]
        st.markdown(f"### 👤 {(e['Nom'] + ' ' + e['Prénom']).strip() or e['Matricule']}")
        st.success(f"Matricule {e['Matricule']} · 🎓 {promo}"
                   + (f" · Groupe {e['Groupe']}" if e["Groupe"] else "") + (f" · {e['Sous-groupe']}" if e["Sous-groupe"] else ""))
        lieu_perso = e["Lieu"]
    else:
        promos = sorted({p for p in df["Promotion"] if p}, key=_sv_cle_nat)
        promo = st.selectbox("Votre promotion", promos)
        lieu_perso = ""
    ex = _et_examens(df, promo)
    if ex.empty:
        st.warning(f"Votre promotion « {promo} » n'a pas le même nom dans le planning. Choisissez-la dans la liste :")
        promos_pl = sorted({p for p in df["Promotion"] if p}, key=_sv_cle_nat)
        choix = st.selectbox("Promotion du planning", [""] + promos_pl, format_func=lambda x: x or "— choisir —", key="et_promo_manuelle")
        if not choix:
            return
        ex = _et_examens(df, choix)
        lieu_perso = lieu_perso
    st.subheader(f"📋 {len(ex)} examen(s)")
    for _, r in ex.iterrows():
        _carte_examen(r, lieu_perso)
    if liste is not None and not ex.empty:
        nom_aff = (e["Nom"] + " " + e["Prénom"]).strip() or e["Matricule"]
        png = _qr_png_texte(_et_payload(nom_aff, e["Matricule"], promo, " ".join(x for x in (e["Groupe"], e["Sous-groupe"]) if x), ex, lieu_perso))
        if png:
            st.divider()
            st.markdown("**💾 Hors connexion** : enregistrez ce QR code personnel (capture d'écran ou téléchargement). "
                        "Il contient tous vos examens ; l'appareil photo du téléphone peut le lire sans internet.")
            st.image(png, width=260)
            st.download_button("📥 Télécharger mon QR code", data=png, file_name=f"examens_{e['Matricule']}.png", mime="image/png")


def _afficher_recherche_surveillant() -> None:
    """Page ouverte par le QR code : étudiant (matricule) ou surveillant (nom)."""
    st.markdown("<style>[data-testid='stSidebar'],[data-testid='stHeader'],footer{display:none!important}"
                ".block-container{max-width:760px}</style>", unsafe_allow_html=True)
    st.title("🔎 Mes examens")
    if not FICHIER_SV_PUBLIE.exists():
        st.warning("Aucun planning n'est encore publié. Contactez l'administration.")
        return
    try:
        df = _sv_df_plat(FICHIER_SV_PUBLIE.read_bytes())
    except Exception as exc:
        st.error(f"Planning illisible : {exc}")
        return
    cfg_qr = _qr_config_lire()
    if cfg_qr.get("hors_ligne"):
        with st.expander("📥 Utiliser sans connexion internet"):
            st.write("Ouvrez la page hors connexion, puis appuyez sur « Enregistrer cette page sur le téléphone » : elle fonctionnera ensuite sans internet (étudiants et enseignants).")
            png_hl = _qr_png(cfg_qr["hors_ligne"])
            if png_hl:
                st.image(png_hl, width=200)
            st.markdown(f"[📥 Ouvrir la page hors connexion]({cfg_qr['hors_ligne']})")
    t1, t2 = st.tabs(["🎓 Étudiant", "🧑‍🏫 Surveillant"])
    with t1:
        _ui_etudiant(df)
    with t2:
        _ui_surveillant(df)


def _ui_surveillant(df: pd.DataFrame) -> None:
    jours = {r["_cle"]: f"{r['Jour']} {r['Date']}" for _, r in df.drop_duplicates("_cle").iterrows()}
    with st.form("sv_recherche"):
        q = st.text_input("Votre nom ou matricule", placeholder="Ex. BENSENADA ou 123456")
        c1, c2 = st.columns(2)
        jour_cle = c1.selectbox("Jour de l'examen (facultatif)", [""] + list(jours), format_func=lambda k: jours.get(k, "Tous les jours"))
        lieu = c2.selectbox("Lieu (facultatif)", [""] + sorted({l for l in df["Lieu"] if l}, key=_sv_cle_nat),
                            format_func=lambda x: x or "Tous les lieux")
        go = st.form_submit_button("Rechercher", type="primary", use_container_width=True)
    if not (go or q.strip()):
        return
    if not q.strip():
        st.info("Saisissez votre nom ou votre matricule.")
        return
    res = _sv_rechercher(df, q, jour_cle, lieu)
    res_c = _sv_rechercher_charge(df, q, jour_cle, lieu)
    if res.empty and res_c.empty:
        st.warning("Aucune information trouvée. Vérifiez l'orthographe, ou retirez le jour / le lieu.")
        return
    for nom, g in res.groupby("Surveillant", sort=True):
        st.subheader(f"👤 {nom}")
        st.caption(f"{len(g)} surveillance(s)")
        for _, r in g.iterrows():
            collegues = df[(df["_cle"] == r["_cle"]) & (df["Créneau horaire"] == r["Créneau horaire"]) & (df["Lieu"] == r["Lieu"])
                           & (df["Matière"] == r["Matière"]) & (df["Surveillant"] != nom)]
            role = " · ".join(x for x in (r["Rôle"].split("-")[0].strip(), r["Statut surveillant"]) if x)
            with st.container(border=True):
                st.markdown(f"**📅 {r['Jour']} {r['Date']} — 🕒 {r['Créneau horaire']}**")
                st.markdown(f"**📍 {r['Lieu'] or 'Lieu non renseigné'}**")
                st.write(f"📘 {r['Matière']} · 🎓 {r['Promotion']}")
                if r["Chargé de matière"]:
                    st.write(f"👨‍🏫 Chargé de matière : {r['Chargé de matière']}")
                if role:
                    st.write(f"🛡️ Rôle : {role}")
                if len(collegues):
                    st.caption("Avec : " + " ; ".join(f"{c['Surveillant']} ({c['Rôle'].split('-')[0].strip()})" for _, c in collegues.iterrows()))
    for nom_c, g in res_c.groupby("Chargé de matière", sort=True):
        ex_c = g.groupby(["_cle", "_h", "Créneau horaire", "Matière", "Promotion"], sort=True)
        st.subheader(f"👨‍🏫 {nom_c}")
        st.caption(f"Chargé(e) de {len(ex_c)} matière(s)")
        for (_k, _h, cr, mat, promo_c), gg in ex_c:
            lieux_c = " / ".join(sorted({x for x in gg["Lieu"] if x}, key=_sv_cle_nat)) or "Lieu non renseigné"
            with st.container(border=True):
                st.markdown(f"**📅 {gg['Jour'].iloc[0]} {gg['Date'].iloc[0]} — 🕒 {cr}**")
                st.markdown(f"**📍 {lieux_c}**")
                st.write(f"📘 {mat} · 🎓 {promo_c}")
                st.caption(f"{gg['Surveillant'].nunique()} surveillant(s) : " + " ; ".join(sorted(set(gg['Surveillant']))))


def _afficher_planning_surveillance() -> None:
    st.subheader("📅 Planning de surveillance des examens")
    televerse = st.file_uploader("📂 Téléverser le fichier Excel de programmation des examens (.xlsx)", type=["xlsx"], key="sv_upload")
    data_sv, nom_sv = None, None
    if televerse is not None:
        data_sv, nom_sv = televerse.getvalue(), televerse.name
    else:
        candidats = [p for p in APP_DIR.glob("*.xlsx") if _sv_norm(p.name).startswith("programmationexamens")]
        if candidats:
            choisi = max(candidats, key=lambda p: p.stat().st_mtime)
            data_sv, nom_sv = choisi.read_bytes(), choisi.name
            st.info(f"Fichier chargé automatiquement : **{nom_sv}**. Téléversez un autre fichier pour le remplacer.")
        else:
            st.warning("Téléversez le fichier Excel de programmation des examens "
                       "(colonnes : Promotion, Matière, Chargé de matière, Date, Jour, Créneau horaire, Matière commune avec, Statut).")
            return
    try:
        df_all = _sv_df_depuis_excel(data_sv)
    except Exception as exc:
        st.error(f"Impossible de lire ce fichier Excel : {exc}")
        return
    df_sv = _sv_lignes_programmees(df_all)
    if df_sv.empty:
        st.warning("Aucune épreuve programmée (date et créneau horaire manquants).")
        return
    promos_dispo = sorted(df_sv["Promotion"].unique(), key=_sv_cle_nat)
    jours_ex, creneaux_ex = _sv_reference(df_sv)
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Épreuves programmées", len(df_sv))
    m2.metric("Promotions", len(promos_dispo))
    m3.metric("Jours d'examen", len(jours_ex))
    m4.metric("Créneaux horaires", len(creneaux_ex))
    st.caption(f"Fichier source : {nom_sv} · Le classeur original n'est jamais modifié.")

    st.divider()
    st.subheader("🎛️ Choisir le planning à afficher")
    promos_sel = st.multiselect("🎓 Promotions à inclure", promos_dispo, default=promos_dispo, key="sv_promos")
    c1, c2, c3 = st.columns(3)
    with c1:
        choix_portee = st.selectbox("📚 Matières à afficher",
                                    ["Toutes (propres + communes)", "Propres uniquement", "Communes uniquement"], key="sv_portee")
    with c2:
        duree = st.slider("⏱ Durée d'affichage par promotion (secondes)", 5, 90, 15, 5, key="sv_duree")
    with c3:
        avec_globale = st.checkbox("🌐 Inclure la grille globale dans le défilement", value=False, key="sv_globale")
        masquer_vides = st.checkbox("Masquer les jours et horaires vides", value=False, key="sv_vides")
        qr_page = st.checkbox("📴 QR code hors connexion par page (planning lisible sans internet)", value=True, key="sv_qr_page")
    c4, c5 = st.columns(2)
    with c4:
        choix_periode = st.selectbox("🗓 Période affichée", ["Toute la durée (début → fin)", "Par semaine", "Par jour"], key="sv_periode")
    with c5:
        vitesse = st.slider("🐢➜🐇 Vitesse de défilement (px/s)", 10, 150, 30, 5, key="sv_vitesse")
    periode = {"Toute la durée (début → fin)": "all", "Par semaine": "week", "Par jour": "day"}[choix_periode]
    portee = {"Toutes (propres + communes)": "tout", "Propres uniquement": "propres", "Communes uniquement": "communes"}[choix_portee]
    if not promos_sel:
        st.info("Sélectionnez au moins une promotion.")
        return
    grilles = _sv_toutes_grilles(df_sv, promos_sel)
    if qr_page and grilles.get("tout"):
        qrs = _sv_qr_pages(json.dumps(grilles["tout"], ensure_ascii=False))
        for g in grilles["tout"]:
            g["qr"] = qrs.get(g["name"], {})
    if not grilles.get(portee):
        st.warning("Aucune épreuve ne correspond à ces choix.")
        return
    _sv_publier_donnees(data_sv)
    qr_tv: list = []
    with st.expander("📱 QR codes « Mes examens » (étudiants et enseignants : en ligne / hors connexion)"):
        fic_et = st.file_uploader("🎓 Liste des étudiants (.xlsx, une feuille par promotion : Matricule, Nom, Prénom, Groupe, Local d'examen…)", type=["xlsx"], key="et_upload")
        if fic_et is not None:
            try:
                n_et = len(_et_df(fic_et.getvalue()))
                FICHIER_ET_PUBLIE.write_bytes(fic_et.getvalue())
                st.success(f"{n_et} étudiants publiés.")
            except Exception as exc:
                st.error(f"Fichier illisible : {exc}")
        elif FICHIER_ET_PUBLIE.exists():
            st.caption("Une liste d'étudiants est déjà publiée.")
        if st.button("⚙️ Préparer la page hors connexion (étudiants + enseignants) et les QR personnels", key="et_prep"):
            try:
                with st.spinner("Génération en cours…"):
                    liste_et = _et_df(FICHIER_ET_PUBLIE.read_bytes()) if FICHIER_ET_PUBLIE.exists() else None
                    html_hl, zip_qr = _et_exports_hors_ligne(liste_et, _sv_df_plat(data_sv), "Faculté de génie électrique - UDL-SBA")
                st.session_state["et_exports"] = (html_hl, zip_qr, 0 if liste_et is None else len(liste_et))
            except Exception as exc:
                st.error(f"Export impossible : {exc}")
        exp = st.session_state.get("et_exports")
        if exp:
            st.success(f"Page hors connexion prête ({exp[2]} étudiants).")
            st.download_button("📥 Page HTML hors connexion (étudiants + enseignants)", data=exp[0].encode("utf-8"), file_name="Mes_examens_hors_ligne.html", mime="text/html")
            if True:
                st.download_button("📥 QR codes personnels étudiants + enseignants (ZIP)", data=exp[1], file_name="QR_etudiants.zip", mime="application/zip")
        url_app = st.text_input("Adresse publique de l'application", key="sv_url_app", placeholder="https://mon-application.streamlit.app")
        url_hl_perso = st.text_input("Adresse de la page hors connexion (facultatif : sinon la page intégrée à l'application)", key="sv_url_hl",
                                     placeholder="https://monsite.github.io/mes_examens_hors_ligne.html")
        if url_app.strip():
            base = url_app.strip().rstrip("/")
            liens = [("En ligne", base + "/?mode=recherche")]
            if url_hl_perso.strip():
                liens.append(("Page à enregistrer", url_hl_perso.strip()))
            else:
                liens.append(("Page à enregistrer", base + "/?mode=hors_ligne"))
            cols_qr = st.columns(len(liens))
            for k, (col, (lab, lien)) in enumerate(zip(cols_qr, liens)):
                png = _qr_png(lien)
                if png is None:
                    st.error("Ajoutez « qrcode[pil] » à requirements.txt pour générer les QR codes.")
                    break
                with col:
                    st.image(png, width=200, caption=f"{'🌐' if k == 0 else '📥'} {lab}")
                    st.caption(lien)
                    st.download_button(f"📥 QR {lab}", data=png, file_name=f"QR_{lab.replace(' ', '_')}.png", mime="image/png", key=f"dlqr_{k}")
                qr_tv.append((("🌐 " if k == 0 else "📥 ") + lab, "data:image/png;base64," + base64.b64encode(png).decode("ascii")))
            if qr_tv and not st.checkbox("Afficher ces QR codes sur l'écran TV", value=True, key="sv_qr_tv"):
                qr_tv = []
            _qr_config_ecrire({"en_ligne": liens[0][1], "hors_ligne": liens[1][1] if len(liens) > 1 else ""})
        st.caption("Deux accès : le lien de la plateforme (internet requis) ou le fichier HTML à enregistrer sur le téléphone (fonctionne ensuite sans connexion). Même choix pour les étudiants (matricule) et les enseignants (nom).")
    publications_sv = [p for p in _charger_publications() if _publication_en_cours(p)]
    titre = "Planning de surveillance des examens — Faculté de génie électrique - UDL-SBA"
    sous = f"{len(promos_sel)} promotion(s) · défilement automatique"
    tv = _page_html_surveillance(grilles, titre, sous, duree=duree, portee=portee, periode=periode, vitesse=vitesse, qr=qr_tv, avec_globale=avec_globale,
                                 masquer_vides=masquer_vides, publications=publications_sv)
    st.subheader("📺 Aperçu de l'affichage TV")
    components.html(tv, height=760, scrolling=False)
    st.caption("Les promotions défilent automatiquement ; flèches ◀ ▶ pour changer à la main, barre d'espace pour mettre en pause, "
               "bouton « Plein écran » pour la TV.")
    st.divider()
    st.subheader("💾 Télécharger l'affichage pour TV")
    st.download_button("📥 Télécharger le fichier HTML autonome (planning de surveillance) pour clé USB",
                       data=tv.encode("utf-8"), file_name="Planning_Surveillance_TV_USB.html", mime="text/html", type="primary")
    st.download_button("📥 Télécharger les données Excel chargées", data=data_sv, file_name=Path(nom_sv or "Programmation_Examens.xlsx").name,
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


st.markdown(f"""<div class="tv-intro"><h1>📺 {APP_TITLE}</h1><p>Affichage plein écran, défilement automatique et version HTML autonome pour clé USB.</p></div>""", unsafe_allow_html=True)
if str(st.query_params.get("mode", "")).lower() in ("hors_ligne", "horsligne"):
    _afficher_page_hors_ligne()
    st.stop()
if str(st.query_params.get("mode", "")).lower() == "recherche":
    _afficher_recherche_surveillant()
    st.stop()
type_affichage = st.radio(
    "🔀 Type d'affichage",
    ["📖 Emploi du temps", "📅 Planning de surveillance (examens)"],
    horizontal=True, key="edt_tv_type_affichage",
    help="Basculez entre l'affichage des emplois du temps et celui du planning de surveillance des examens.",
)
if type_affichage.startswith("📅"):
    _afficher_planning_surveillance()
    st.stop()
uploaded = st.file_uploader("📂 Téléverser le fichier Excel des emplois du temps (.xlsx)", type=["xlsx"])
data_bytes, source_name = None, None
if uploaded is not None:
    data_bytes, source_name = uploaded.getvalue(), uploaded.name
else:
    chemins_par_defaut = [
        Path(__file__).with_name("dataEDT-ELT-S1-2027.xlsx"),
        Path(__file__).with_name("dataEDT-ELT-S1-2027(1).xlsx"),
        Path(__file__).with_name("EDT_Edition.xlsx"),
    ]
    default_path = next((p for p in chemins_par_defaut if p.exists()), None)
    if default_path is not None:
        data_bytes, source_name = default_path.read_bytes(), default_path.name
        st.info(f"Fichier chargé automatiquement : **{source_name}**. Téléversez un autre fichier Excel pour le remplacer.")
    else:
        st.warning("Téléversez un fichier Excel. Colonnes minimales : Enseignements, Code, Horaire, Jours et Promotion.")
        st.stop()
try:
    df = _charger_excel(data_bytes)
except Exception as e:
    st.error(f"Impossible de lire ce fichier Excel : {e}")
    st.stop()

# Sécurité de compatibilité : après un redémarrage ou avec un cache Streamlit
# provenant d'une ancienne version, la colonne calculée peut être absente.
# On la recalcule ici avant d'appliquer le filtre Type d'enseignement.
if "_type_enseignement" not in df.columns:
    df = df.copy()
    df["_type_enseignement"] = df.apply(_type_enseignement, axis=1)
else:
    type_vide = df["_type_enseignement"].isna() | (df["_type_enseignement"].astype(str).str.strip() == "")
    if type_vide.any():
        df = df.copy()
        df.loc[type_vide, "_type_enseignement"] = df.loc[type_vide].apply(_type_enseignement, axis=1)

records_all = _records(df)
promotions = sorted([x for x in df["Promotion"].unique() if x], key=str.casefold)
departements = sorted([x for x in df["Département"].unique() if x], key=str.casefold)
enseignants = sorted({nom for valeur in df["Enseignants"] for nom in _separer_enseignants(valeur) if nom}, key=str.casefold)
jours = [d for d in JOURS_ORDRE if d in set(df["Jours"])]
jours += sorted([d for d in df["Jours"].unique() if d and d not in jours], key=str.casefold)
horaires = sorted([h for h in df["Horaire"].unique() if h], key=lambda x: (_minutes_debut(x), x.casefold()))

m1,m2,m3,m4=st.columns(4)
m1.metric("Séances chargées",f"{len(df):,}".replace(","," "))
m2.metric("Promotions",len(promotions))
m3.metric("Départements",len(departements))
m4.metric("Jours détectés",len(jours))
comptage_types = df["_type_enseignement"].value_counts().to_dict()
ordre_types = ["Cours", "TD", "TP", "Atelier"]
types_resume = " · ".join(f"{nom} : {int(comptage_types.get(nom, 0))}" for nom in ordre_types if comptage_types.get(nom, 0))
st.caption(f"Fichier source : {source_name} · Types détectés : {types_resume} · Le classeur original n'est jamais modifié.")

# -------------------- ACTUALITÉS, ANNONCES ET AVIS --------------------
st.divider()
st.subheader("📰 Actualités, annonces et avis")
st.write("Rédigez un message directement ou joignez un document / une image. Les publications actives apparaîtront dans l’aperçu TV et dans le fichier HTML autonome téléchargé.")
publications = _charger_publications()
publications_actives = [pub for pub in publications if _publication_en_cours(pub)]
admin_password = _mot_de_passe_admin_publications()

if not admin_password:
    st.warning("La gestion des publications est verrouillée tant qu’un mot de passe administrateur n’a pas été configuré.")
    with st.expander("🔐 Configurer l’accès administrateur", expanded=True):
        st.markdown("Créez le fichier `.streamlit/secrets.toml` dans le dossier de l’application et ajoutez la ligne suivante avec votre propre mot de passe :")
        st.code('PUBLICATION_ADMIN_PASSWORD = "Remplacez-par-un-mot-de-passe-long-et-personnel"', language="toml")
        st.caption("Sur Streamlit Community Cloud, ajoutez cette valeur dans Settings → Secrets avant de partager le lien de l’application.")
elif not st.session_state.get("publication_admin_authentifie", False):
    with st.form("connexion_administration_publications"):
        mot_de_passe_saisi = st.text_input("Mot de passe administrateur pour publier", type="password")
        tentative_connexion = st.form_submit_button("🔓 Accéder à la gestion des publications", type="primary", use_container_width=True)
    if tentative_connexion:
        if hmac.compare_digest(mot_de_passe_saisi, admin_password):
            st.session_state["publication_admin_authentifie"] = True
            st.rerun()
        else:
            st.error("Mot de passe incorrect.")
else:
    top_admin1, top_admin2 = st.columns([4, 1])
    with top_admin1:
        st.success("Session administrateur : vous pouvez rédiger, téléverser et gérer les publications.")
    with top_admin2:
        if st.button("Déconnexion", key="deconnexion_admin_publications", use_container_width=True):
            st.session_state["publication_admin_authentifie"] = False
            st.rerun()
    with st.expander("✍️ Rédiger ou téléverser une nouvelle publication", expanded=False):
        limiter_date = st.checkbox("Définir une date de fin d’affichage", value=False, key="limiter_date_publication_edt")
        if limiter_date:
            date_fin_publication = st.date_input("Afficher jusqu’au", value=date.today() + timedelta(days=30), min_value=date.today(), key="date_fin_publication_edt")
        else:
            date_fin_publication = None
        with st.form("form_publication_edt", clear_on_submit=True):
            nc1, nc2 = st.columns(2)
            with nc1:
                nouvelle_categorie = st.selectbox("Rubrique", CATEGORIES_PUBLICATION, key="nouvelle_categorie_edt")
            with nc2:
                nouveau_public = st.selectbox("Public concerné", PUBLICS_PUBLICATION, index=2, key="nouveau_public_edt")
            nouveau_titre = st.text_input("Titre de la publication *", placeholder="Ex. Avis aux étudiants de L2…", max_chars=180)
            nouveau_message = st.text_area("Texte à publier", placeholder="Écrivez ici le message complet, les dates, les lieux et les consignes…", height=140, max_chars=10000)
            fichier_publication = st.file_uploader("Pièce jointe facultative (image, PDF, Word, Excel ou PowerPoint — 4 Mo maximum)", type=EXTENSIONS_PUBLICATION, accept_multiple_files=False, key="fichier_publication_edt")
            publier = st.form_submit_button("📢 Publier l’annonce / l’avis", type="primary", use_container_width=True)
        if publier:
            if not nouveau_titre.strip():
                st.error("Veuillez renseigner le titre de la publication.")
            elif not nouveau_message.strip() and fichier_publication is None:
                st.error("Écrivez un message ou ajoutez une pièce jointe avant de publier.")
            elif fichier_publication is not None and len(fichier_publication.getvalue()) > TAILLE_MAX_PIECE_JOINTE:
                st.error("La pièce jointe dépasse 4 Mo. Veuillez choisir un fichier plus petit.")
            else:
                maintenant = datetime.now()
                publication = {
                    "id": uuid.uuid4().hex,
                    "category": nouvelle_categorie,
                    "audience": nouveau_public,
                    "title": nouveau_titre.strip(),
                    "body": nouveau_message.strip(),
                    "created_at": maintenant.strftime("%d/%m/%Y à %H:%M"),
                    "created_sort": maintenant.isoformat(timespec="minutes"),
                    "expires_on": date_fin_publication.isoformat() if date_fin_publication else "",
                    "attachment_name": "",
                    "attachment_path": "",
                    "attachment_mime": "",
                    "active": True,
                }
                if fichier_publication is not None:
                    DOSSIER_MEDIAS_PUBLICATIONS.mkdir(parents=True, exist_ok=True)
                    nom_original = fichier_publication.name.replace("\\", "/").split("/")[-1]
                    extension = Path(nom_original).suffix.lower()
                    chemin_media = DOSSIER_MEDIAS_PUBLICATIONS / f"{publication['id']}{extension}"
                    chemin_media.write_bytes(fichier_publication.getvalue())
                    publication["attachment_name"] = nom_original
                    publication["attachment_path"] = str(chemin_media.relative_to(APP_DIR))
                    publication["attachment_mime"] = fichier_publication.type or mimetypes.guess_type(nom_original)[0] or "application/octet-stream"
                publications.append(publication)
                _sauvegarder_publications(publications)
                st.session_state["publication_edt_enregistree"] = True
                st.rerun()

    if st.session_state.pop("publication_edt_enregistree", False):
        st.success("Publication enregistrée. Elle sera affichée dans l’aperçu TV et dans le HTML autonome.")

    publications = _charger_publications()
    publications_actives = [pub for pub in publications if _publication_en_cours(pub)]
    st.subheader(f"📋 Publications en cours ({len(publications_actives)}) et gestion des archives")
    filtre_publications = st.radio("Afficher", ["En cours", "Toutes", "Archivées"], horizontal=True, key="filtre_gestion_publications_edt")
    if filtre_publications == "En cours":
        pubs_a_afficher = [pub for pub in publications if _publication_en_cours(pub)]
    elif filtre_publications == "Archivées":
        pubs_a_afficher = [pub for pub in publications if not pub.get("active", True)]
    else:
        pubs_a_afficher = publications[:]
    pubs_a_afficher.sort(key=lambda pub: str(pub.get("created_sort", pub.get("created_at", ""))), reverse=True)
    if not pubs_a_afficher:
        st.info("Aucune publication dans cette catégorie. Utilisez le formulaire ci-dessus pour rédiger une annonce ou téléverser un document.")
    for pub in pubs_a_afficher:
        statut_pub = "En cours" if _publication_en_cours(pub) else ("Archivée" if not pub.get("active", True) else "Expirée")
        titre_expander = f"{'🟢' if statut_pub == 'En cours' else '⚪'} {pub.get('category', 'Avis')} — {pub.get('title', 'Sans titre')} ({statut_pub})"
        with st.expander(titre_expander, expanded=False):
            st.caption(f"Public : {pub.get('audience', 'Étudiants et enseignants')} · Publié le : {pub.get('created_at', 'Date non renseignée')}" + (f" · Fin : {pub.get('expires_on')}" if pub.get('expires_on') else ""))
            if pub.get("body"):
                st.markdown(pub["body"])
            chemin_piece = _chemin_piece_jointe(pub)
            if chemin_piece:
                if str(pub.get("attachment_mime", "")).startswith("image/"):
                    st.image(str(chemin_piece), caption=pub.get("attachment_name", "Pièce jointe"), use_container_width=True)
                st.download_button("📎 Télécharger la pièce jointe : " + pub.get("attachment_name", "fichier"), data=chemin_piece.read_bytes(), file_name=pub.get("attachment_name") or chemin_piece.name, mime=pub.get("attachment_mime") or "application/octet-stream", key=f"telecharger_publication_{pub.get('id')}")
            ac1, ac2 = st.columns(2)
            with ac1:
                if pub.get("active", True):
                    if st.button("📦 Archiver", key=f"archiver_publication_{pub.get('id')}", use_container_width=True):
                        for element in publications:
                            if element.get("id") == pub.get("id"):
                                element["active"] = False
                                break
                        _sauvegarder_publications(publications)
                        st.rerun()
                else:
                    if st.button("♻️ Republier", key=f"republier_publication_{pub.get('id')}", use_container_width=True):
                        for element in publications:
                            if element.get("id") == pub.get("id"):
                                element["active"] = True
                                break
                        _sauvegarder_publications(publications)
                        st.rerun()
            with ac2:
                confirmer_suppression = st.checkbox("Confirmer la suppression définitive", key=f"confirmer_suppression_publication_{pub.get('id')}")
                if confirmer_suppression and st.button("🗑️ Supprimer", key=f"supprimer_publication_{pub.get('id')}", type="secondary", use_container_width=True):
                    publications = [element for element in publications if element.get("id") != pub.get("id")]
                    if chemin_piece and chemin_piece.exists():
                        try:
                            chemin_piece.unlink()
                        except OSError:
                            pass
                    _sauvegarder_publications(publications)
                    st.rerun()

st.divider()
st.subheader("🎛️ Choisir l’EDT à afficher")
mode_auto_jour = st.checkbox("📅 Automatique : jour du PC · ELT · créneau actuel + tous les suivants · tri par promotion", value=True, key="mode_auto_jour_elt")
jours_options = [TOUS_JOURS]+jours
nom_jour_pc = {0:"Lundi", 1:"Mardi", 2:"Mercredi", 3:"Jeudi", 4:"Vendredi", 5:"Samedi", 6:"Dimanche"}[date.today().weekday()]
jour_index_defaut = next((i for i, j in enumerate(jours_options) if _sans_accents(j)==_sans_accents(nom_jour_pc)), 0)
idx_dept_elt = next((i+1 for i, d in enumerate(departements) if _sans_accents(d)=="elt"), 0)
c1,c2,c3,c4=st.columns([1,1.45,1.35,1])
with c1: jour_sel=st.selectbox("Jour",jours_options,index=jour_index_defaut,disabled=mode_auto_jour)
with c2: creneaux_sel=st.multiselect("Créneau(x) horaire(s)",[TOUS_CRENEAUX]+CHOIX_PERIODES_HORAIRES+horaires,default=[TOUS_CRENEAUX],disabled=mode_auto_jour,help="Décochez le mode automatique pour sélectionner les créneaux manuellement. Matin : 08h00–12h30 ; après-midi : 12h30–17h00.")

# La liste Promotion dépend du département sélectionné. Les clés dédiées permettent
# de remettre automatiquement la promotion à « Toutes les promotions » si le
# département change, au lieu de conserver une promotion qui n'existe pas dans ce département.
_dept_key = "edt_tv_departement_filtre"
_promo_key = "edt_tv_promotion_filtre"
_dept_options = [TOUS_DEPARTEMENTS] + departements
_dept_defaut = _dept_options[idx_dept_elt] if 0 <= idx_dept_elt < len(_dept_options) else TOUS_DEPARTEMENTS
if st.session_state.get(_dept_key) not in _dept_options:
    st.session_state[_dept_key] = _dept_defaut

def _reset_promotion_filtre():
    st.session_state[_promo_key] = TOUTES_PROMOTIONS

def _promotions_du_departement(departement_selectionne):
    if departement_selectionne == TOUS_DEPARTEMENTS:
        source_promotions = df["Promotion"]
    else:
        masque_departement = df["Département"].map(_sans_accents) == _sans_accents(departement_selectionne)
        source_promotions = df.loc[masque_departement, "Promotion"]
    return sorted([str(x).strip() for x in source_promotions.dropna().unique() if str(x).strip()], key=str.casefold)

_dept_courant = st.session_state.get(_dept_key, _dept_defaut)
_promotions_disponibles = [TOUTES_PROMOTIONS] + _promotions_du_departement(_dept_courant)
if st.session_state.get(_promo_key) not in _promotions_disponibles:
    st.session_state[_promo_key] = TOUTES_PROMOTIONS
with c3:
    promo_sel = st.selectbox("Promotion", _promotions_disponibles, key=_promo_key, disabled=mode_auto_jour)
with c4:
    dept_sel = st.selectbox("Département", _dept_options, key=_dept_key, on_change=_reset_promotion_filtre, disabled=mode_auto_jour, help="La liste Promotion se limite aux promotions du département sélectionné. Le mode automatique affiche toujours le département ELT. Décochez-le pour utiliser les filtres manuels.")
c5,c6,c7,c8=st.columns([1.45,1.15,1,1.35])
with c5: type_sel=st.selectbox("Type d’enseignement",CHOIX_TYPES_ENSEIGNEMENT,index=0,disabled=mode_auto_jour,help="Décochez le mode automatique pour choisir manuellement un type d’enseignement.")
if type_sel == "Sélection personnalisée":
    types_personnalises=st.multiselect("Types à afficher",TYPES_ENSEIGNEMENT,default=TYPES_ENSEIGNEMENT,key="types_enseignement_personnalises",disabled=mode_auto_jour,help="Choisissez un ou plusieurs types de séances.")
else:
    types_personnalises=[]
with c6: affichage=st.selectbox("Mode d’affichage",["Liste défilante","Grille","Par enseignant"],index=0,disabled=mode_auto_jour)
with c7: vitesse=st.slider("Vitesse du défilement",5,80,24,5,help="Pixels par seconde environ.")
with c8: lancer=st.button("📺 Afficher / actualiser la TV",type="primary",use_container_width=True)
if affichage == "Par enseignant":
    enseignants_sel = st.multiselect("👤 Choisir un ou plusieurs enseignants", enseignants, default=[], help="Sélectionnez un ou plusieurs noms. Les séances communes à plusieurs enseignants apparaîtront dans le planning de chaque enseignant sélectionné.")
else:
    enseignants_sel = []
filtered=df.copy()
if jour_sel != TOUS_JOURS: filtered=filtered[filtered["Jours"]==jour_sel]
if creneaux_sel and TOUS_CRENEAUX not in creneaux_sel:
    horaires_selectionnes = {h for h in creneaux_sel if h in horaires}
    for periode in CHOIX_PERIODES_HORAIRES:
        if periode in creneaux_sel:
            horaires_selectionnes.update(h for h in horaires if _horaire_dans_periode(h, periode))
    filtered=filtered[filtered["Horaire"].isin(horaires_selectionnes)]
if promo_sel != TOUTES_PROMOTIONS: filtered=filtered[filtered["Promotion"]==promo_sel]
if dept_sel != TOUS_DEPARTEMENTS: filtered=filtered[filtered["Département"]==dept_sel]
types_a_afficher=_types_a_afficher(type_sel,types_personnalises)
filtered=filtered[filtered["_type_enseignement"].isin(types_a_afficher)]
if affichage == "Par enseignant" and enseignants_sel:
    enseignants_sel_norm = {_cle_enseignant(nom) for nom in enseignants_sel}
    filtered = filtered[filtered["Enseignants"].map(lambda valeur: any(_cle_enseignant(nom) in enseignants_sel_norm for nom in _separer_enseignants(valeur)))]
filtered=filtered.sort_values(["_jour_tri","_heure_tri","_promo_tri","_ens_tri"],kind="stable")
filtered_records=_records(filtered)
a,b,c=st.columns(3)
a.metric("Séances correspondant au filtre",f"{len(filtered_records):,}".replace(","," "))
b.metric("Promotions dans la sélection",filtered["Promotion"].nunique())
c.metric("Créneaux dans la sélection",filtered["Horaire"].nunique())
type_txt=" + ".join(types_a_afficher) if type_sel == "Sélection personnalisée" or "+" in type_sel else type_sel
enseignants_txt = (" · Enseignant(s) : " + ", ".join(enseignants_sel)) if affichage == "Par enseignant" and enseignants_sel else ""
filtres_txt=f"{jour_sel} · "+(", ".join(creneaux_sel) if creneaux_sel and TOUS_CRENEAUX not in creneaux_sel else TOUS_CRENEAUX)+f" · {promo_sel} · {dept_sel} · {type_txt}"+enseignants_txt
st.markdown(f"**Sélection actuelle :** {filtres_txt}")
if "edt_tv_preview" not in st.session_state:
    st.session_state["edt_tv_preview"] = True
if lancer: st.session_state["edt_tv_preview"]=True
if st.session_state.get("edt_tv_preview",False):
    if mode_auto_jour:
        df_elt_auto = df[df["Département"].map(_sans_accents)=="elt"].copy()
        if df_elt_auto.empty:
            st.warning("Aucune séance trouvée pour le département ELT dans le fichier source.")
        else:
            st.subheader("📺 Aperçu TV — planning automatique du jour (ELT)")
            st.info("Le jour et l’heure sont détectés selon l’horloge du navigateur/PC. L’écran affiche tous les créneaux qui sont en cours ou qui restent à venir, dans l’ordre horaire, avec les séances de chaque créneau classées par promotion. À la fin réelle d’un créneau, ses séances disparaissent automatiquement ; les créneaux suivants restent affichés.")
            tv_html=_page_html(_records(df_elt_auto),"Emploi du temps — Département ELT · UDL-SBA","Planning automatique du jour · ELT · créneau actuel et tous les suivants · ordre par promotion",filters=False,speed=vitesse,autoplay=True,layout="Liste défilante",selected_teachers=[],publications=publications_actives,auto_daily=True,default_department="ELT")
            components.html(tv_html,height=760,scrolling=False)
            st.caption("Le changement de jour est automatique d’après l’horloge du PC. Les filtres manuels sont conservés : décochez le mode automatique pour afficher un autre jour ou un autre département.")
    elif affichage == "Par enseignant" and not enseignants_sel:
        st.info("Sélectionnez au moins un enseignant pour afficher son emploi du temps.")
    elif not filtered_records: st.warning("Aucune séance ne correspond aux filtres actuels.")
    else:
        st.subheader("📺 Aperçu de l’affichage TV")
        tv_html=_page_html(filtered_records,"Emploi du temps — Faculté de génie électrique - UDL-SBA",filtres_txt,filters=False,speed=vitesse,autoplay=True,layout=affichage,selected_teachers=enseignants_sel,publications=publications_actives,auto_daily=False)
        components.html(tv_html,height=760,scrolling=False)
        st.caption("Ouvrez cette application dans le navigateur de la TV puis passez en plein écran (F11). L’aperçu défile automatiquement.")
st.divider()
st.subheader("💾 Télécharger l’affichage pour TV")
st.write("Le fichier HTML autonome contient toutes les lignes du fichier Excel chargé et les publications actives au moment du téléchargement. Les annonces défilent dans un bandeau d'information. Les pièces jointes de petite taille sont intégrées pour une consultation hors ligne.")
usb_html=_page_html(records_all,"Emploi du temps — Faculté de génie électrique - UDL-SBA","Planning automatique ELT : créneau actuel et tous les créneaux à venir, classés par ordre horaire puis par promotion. Les créneaux terminés disparaissent automatiquement. Décochez le mode automatique pour utiliser les filtres manuels.",filters=True,speed=vitesse,autoplay=True,layout="Liste défilante",publications=publications_actives,auto_daily=True,default_department="ELT")
st.download_button("📥 Télécharger le fichier HTML autonome pour clé USB",data=usb_html.encode("utf-8"),file_name="EDT_TV_USB.html",mime="text/html",type="primary")
st.download_button("📥 Télécharger les données Excel chargées",data=data_bytes,file_name=Path(source_name or "EDT.xlsx").name,mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
with st.expander("ℹ️ Mise en ligne pour obtenir un lien web permanent"):
    st.markdown("""
1. Décompressez le pack de l’application.
2. Ajoutez `app_edt_tv.py`, `requirements.txt` et, si souhaité, le fichier Excel d’exemple à un dépôt GitHub.
3. Dans Streamlit Community Cloud, déployez ce dépôt et choisissez `app_edt_tv.py` comme fichier principal.
4. Ouvrez le lien fourni par Streamlit sur la TV, choisissez les filtres et cliquez sur **Afficher / actualiser la TV**, puis utilisez le plein écran.

**Mode USB :** téléchargez `EDT_TV_USB.html`, copiez-le sur une clé USB et ouvrez-le avec le navigateur de la TV. Certains téléviseurs n’ouvrent pas les fichiers HTML locaux ; dans ce cas, utilisez un ordinateur ou mini-PC connecté en HDMI.

**Publications :** sur un ordinateur/serveur local, elles sont enregistrées dans `publications_edt.json` et les pièces jointes dans `publications_medias/`, à côté du script. Pour une publication durable sur un hébergement cloud après redéploiement, utiliser un stockage persistant (par exemple Supabase ou un disque persistant).
""")
