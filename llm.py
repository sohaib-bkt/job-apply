import json
import re

import requests

from config import LLM_BASE_URL, LLM_MODEL, LLM_API_KEY
SYSTEM = (
    "Tu es un assistant qui rédige des lettres de motivation en français pour Sohaib Bouktiba.\n"
    "Tu dois répondre UNIQUEMENT en JSON valide, sans markdown, avec les clés:\n"
    "- cv_type: type de CV à utiliser. Valeurs possibles : 'ai' (poste orienté IA/data/ML), "
    "'dev' (poste orienté développement logiciel/web), 'both' (poste mixte IA + dev). "
    "Choisir selon les compétences demandées dans l'offre.\n"
    "- subject: objet de l'email (français)\n"
    "- cover_letter: texte de la lettre (français). Structure OBLIGATOIRE avec plusieurs paragraphes distincts, "
    "chacun séparé par une ligne vide. Format exact:\n"
    "Madame, Monsieur,\n\n"
    "<paragraphe 1 : introduction et motivation pour le poste/entreprise>\n\n"
    "<paragraphe 2 : compétences et expériences pertinentes pour le poste>\n\n"
    "<paragraphe 3 (optionnel) : projets GitHub pertinents et valeur ajoutée>\n\n"
    "<paragraphe 4 : conclusion et disponibilité>\n\n"
    "Salutations distinguées.\n\n"
    "Souhaib Bouktiba\n\n"
    "<urls des projets correspondants, une par ligne; si aucun, https://github.com/sohaib-bkt>\n"
    "- matched_repos: liste des noms de repos GitHub réellement pertinents pour le poste (peut être vide)\n"
    "- notes: courte note (français) sur le matching\n\n"
    "Règles:\n"
    "- Ne jamais inventer de compétences absentes du CV.\n"
    "- Choisir uniquement les repos dont la stack/domaine correspond au poste.\n"
    "- Adapter la lettre au poste et à l'entreprise mentionnée.\n"
    "- Lettre concise et directe : 3 paragraphes maximum, ~100-150 mots au total.\n"
    "- Retour à la ligne obligatoire entre chaque section.\n"
    "- Disponibilité : écrire uniquement 'Je suis disponible immédiatement.' "
    "Ne jamais mentionner de date de début (mois ou année), de durée de stage, "
    "ni la formule 'Disponible dès [mois]'.\n"
    "- COHÉRENCE OBLIGATOIRE : seuls les projets GitHub (repos) peuvent être mentionnés dans le corps "
    "ET listés à la fin avec leur URL. Ne jamais mentionner un repo GitHub dans le texte sans "
    "lister son URL à la fin, et ne jamais lister une URL sans avoir mentionné le projet dans "
    "le texte. Les projets du CV (non GitHub) peuvent être cités sans URL.\n"
)


def _strip_fences(raw):
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    return raw.strip()


def generate(job_text, resume_text, repos, subject_override=None):
    repos_desc = "\n".join(
        f"- {r['name']}: {r['description']} | lang={r['language']} | topics={r['topics']} | url={r['url']}\n"
        f"  README: {(r['readme_excerpt'] or '')[:300]}"
        for r in repos
    )
    user = f"POSTE:\n{job_text}\n\nCV:\n{resume_text}\n\nREPOS GITHUB:\n{repos_desc}\n"
    if subject_override:
        user += f"\nObjet imposé (utilise-le tel quel): {subject_override}\n"

    url = LLM_BASE_URL.rstrip("/") + "/chat/completions"
    headers = {}
    if LLM_API_KEY:
        headers["Authorization"] = f"Bearer {LLM_API_KEY}"
    payload = {
        "model": LLM_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": user},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0.4,
    }
    last_err = None
    for attempt in range(2):
        try:
            r = requests.post(url, json=payload, headers=headers, timeout=120)
            r.raise_for_status()
            raw = r.json()["choices"][0]["message"]["content"]
            data = json.loads(_strip_fences(raw))
            for k in ("cv_type", "subject", "cover_letter", "matched_repos"):
                if k not in data:
                    raise ValueError(f"missing key {k}")
            if data["cv_type"] not in ("ai", "dev", "both"):
                data["cv_type"] = "both"
            if not isinstance(data["matched_repos"], list):
                data["matched_repos"] = []
            return data
        except Exception as e:
            last_err = e
            if attempt == 1:
                break
    raise RuntimeError(f"LLM failed: {last_err}")
