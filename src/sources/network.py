"""Rede: pessoas e empresas do nicho para seguir no LinkedIn (data/people.json, data/companies.json).

Fontes (sem login, sem scraping do LinkedIn):
  - Google via SerpAPI: perfis públicos (linkedin.com/in) e páginas de empresa (linkedin.com/company),
    com rodízio diário de termos;
  - autores dos posts do LinkedIn aprovados pelo juiz (quem posta sobre o tema é ótimo para seguir);
  - empresas que abriram vagas do nicho (link de busca da empresa no LinkedIn).
Tudo passa pelo juiz LLM; entram no máximo `network.max_people` e `network.max_companies` novos por dia.
"""
from __future__ import annotations

import json
import re
from datetime import date
from urllib.parse import quote_plus

from common import DATA, item, log
from dedup import _norm_url
from sources import websearch

PEOPLE = DATA / "people.json"
COMPANIES = DATA / "companies.json"


def load(path) -> list[dict]:
    if not path.exists():
        return []
    text = path.read_text("utf-8")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        if "<<<<<<<" not in text:
            raise
    # o git deixou marcas de conflito: lê os dois lados e junta, sem perder ninguém
    lados, lado = {"a": [], "b": []}, None
    for line in text.splitlines():
        if line.startswith("<<<<<<<"):
            lado = "a"
        elif line.startswith("=======") and lado == "a":
            lado = "b"
        elif line.startswith(">>>>>>>"):
            lado = None
        else:
            for k in ("a", "b") if lado is None else (lado,):
                lados[k].append(line)
    out = {}
    for k in ("a", "b"):
        for x in json.loads("\n".join(lados[k])):
            out.setdefault((x.get("nome") or x["url"]).lower(), x)
    log.info("network: %s tinha marcas de conflito do git; recuperei %d itens", path.name, len(out))
    return list(out.values())


def _term_of_day(terms: list[str], offset: int = 0) -> str:
    return terms[(date.today().toordinal() + offset) % len(terms)]


def _clean_name(title: str) -> str:
    return re.split(r"\s[-|–—]\s", title)[0].strip()


def search_people(cfg: dict) -> list[dict]:
    # termos testados no DuckDuckGo (multipalavra incomum volta vazio)
    term = _term_of_day(cfg["queries"].get("linkedin_ddg") or cfg["queries"]["network"])
    out = []
    # O Google às vezes ignora o filtro site: com caminho; se vier pouco perfil, tenta o formato alternativo
    found = websearch.cascade([
        ("ddg", f'"{term}" site:linkedin.com/in', None),
        ("google", f'"{term}" site:linkedin.com/in/', None),
    ], lambda r: "linkedin.com/in/" in r["url"], want=5, label="network", first=cfg.get("_prioridade", "alta"))
    for r in found:
        out.append(item("pessoa", r["titulo"], r["url"].split("?")[0], nome=_clean_name(r["titulo"]),
                        texto=f"{r['titulo']}. {r['texto']}", fonte="Perfil público no LinkedIn"))
    log.info("network: %d perfis após a consulta", len(out))
    return out


def search_companies(cfg: dict) -> list[dict]:
    if date.today().weekday() not in cfg.get("network", {}).get("companies_weekdays", [0, 2, 4]):
        return []  # economiza buscas: empresas mudam devagar
    terms = cfg["queries"]["network"]
    q = " OR ".join(f'"{t}"' for t in (_term_of_day(terms, 3), _term_of_day(terms, 5)))
    out = []
    for r in websearch.serpapi(f"({q}) site:linkedin.com/company/", recency=None, priority="baixa"):
        if "linkedin.com/company/" in r["url"]:
            out.append(item("empresa", r["titulo"], r["url"].split("?")[0], nome=_clean_name(r["titulo"]),
                            texto=f"{r['titulo']}. {r['texto']}", fonte="Página no LinkedIn"))
    return out


def _author_name(post_title: str, slug: str) -> str:
    """'Maria Silva's Post' / 'Publicação de Maria Silva' / 'Maria Silva on LinkedIn: ...' -> nome."""
    for pat in (r"^(.+?)['’]s Post", r"^Publicação de (.+?)(,|$)", r"^(.+?) on LinkedIn", r"^(.+?) no LinkedIn"):
        m = re.search(pat, post_title)
        if m:
            return m.group(1).strip()
    words = [w for w in slug.split("-") if not re.search(r"\d", w)]  # tira sufixos numéricos do link
    return " ".join(words).title() or slug


def authors_from_posts(posts: list[dict]) -> list[dict]:
    """linkedin.com/posts/<perfil>_<slug>-activity-... -> linkedin.com/in/<perfil>"""
    out = []
    for p in posts:
        m = re.search(r"linkedin\.com/posts/([^_/?]+)_", p["url"])
        if m:
            out.append(item("pessoa", p["titulo"], f"https://www.linkedin.com/in/{m.group(1)}/",
                            nome=_author_name(p["titulo"], m.group(1)), fonte="Autor de post",
                            resumo=f"Publicou: {p.get('resumo') or p['titulo']}"))
    return out


def companies_from_jobs(jobs: list[dict]) -> list[dict]:
    out = []
    for j in jobs:
        name = (j.get("empresa") or "").strip()
        if name and name.lower() not in ("upwork", "anywhere", "confidential", "confidencial"):
            url = f"https://www.linkedin.com/search/results/companies/?keywords={quote_plus(name)}"
            out.append(item("empresa", name, url, nome=name, fonte="Contratando no nicho",
                            resumo=f"Tem vaga aberta: {j['titulo']}"))
    return out


def _key(url: str) -> str:
    """Link de BUSCA do LinkedIn (?keywords=Empresa) só difere na consulta: não pode perder o '?'."""
    return url.strip().lower() if "/search/" in url else _norm_url(url)


def _merge(path, new: list[dict], day: str, limit: int) -> list[dict]:
    path.parent.mkdir(parents=True, exist_ok=True)
    current = load(path)
    for c in current:
        c["novo"] = c.get("desde") == day
    known = {_key(c["url"]) for c in current} | {c.get("nome", "").lower() for c in current}
    added = 0
    for n in new:
        if added >= limit:
            break
        if _key(n["url"]) in known or n.get("nome", "").lower() in known:
            continue
        entry = {k: n.get(k) for k in ("nome", "titulo", "url", "resumo", "motivo", "fonte") if n.get(k)}
        if n.get("texto"):  # headline + trecho público: base para a análise do seu perfil
            entry["perfil_publico"] = n["texto"][:600]
        entry.update(desde=day, novo=True)
        current.insert(0, entry)
        known |= {_key(n["url"]), n.get("nome", "").lower()}
        added += 1
    path.write_text(json.dumps(current, ensure_ascii=False, indent=1), "utf-8")
    return current


def update(cfg: dict, day: str, approved_posts: list[dict], new_jobs: list[dict], judge,
           people_path=None, companies_path=None) -> dict:
    """people_path/companies_path: a trilha de fraude guarda a rede dela em data/fraude/."""
    net = cfg.get("network", {})
    people, companies = [], []
    try:
        people = judge(search_people(cfg))
    except Exception as e:
        log.warning("network/pessoas falhou: %s", e)
    try:
        companies = judge(search_companies(cfg))
    except Exception as e:
        log.warning("network/empresas falhou: %s", e)
    # autores de posts aprovados e empresas contratando já são relevantes por construção
    people = authors_from_posts(approved_posts) + people
    companies = companies + companies_from_jobs(new_jobs)
    p = _merge(people_path or PEOPLE, people, day, net.get("max_people", 5))
    c = _merge(companies_path or COMPANIES, companies, day, net.get("max_companies", 3))
    log.info("network: %d pessoas (%d novas), %d empresas (%d novas)",
             len(p), sum(x["novo"] for x in p), len(c), sum(x["novo"] for x in c))
    return {"pessoas_novas": sum(x["novo"] for x in p), "empresas_novas": sum(x["novo"] for x in c)}
