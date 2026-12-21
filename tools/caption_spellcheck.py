"""v1.106.16 (QA 16/16) automatic caption spell-check – run it on every build:

    python tools/caption_spellcheck.py                  # from zeo-hrms/; exit code 1 when a likely typo is found
    python tools/caption_spellcheck.py --all            # also the words that are only unknown (names, codes, terms) – to review
    python tools/caption_spellcheck.py --json out.json

What it reads – the words people see:
  * every English text of the language pack (i18n/packs/ar.json keys: menus, buttons, labels, messages, help),
  * the text and the visible attributes (placeholder, title, label, tooltip, aria-label) of every Angular template,
  * label / title / placeholder / text / caption / hint strings in the Angular TypeScript (menus, columns, cards),
  * verbose_name, help_text and choice labels of the Django models and tr() / _t() texts.

A *likely typo* is an unknown word that is one letter away from a word that exists – in the English dictionary and also in ZEO's
own captions (e.g. "Recieved" → "Received", "Acount" → "Account"). Names, codes and trade terms (ZKTeco, Mudad, GOSI) are left alone:
they are not one letter away from a word ZEO uses. Words to accept are added to tools/caption_words.txt (one per line).
Needs: pip install pyspellchecker.
"""
import json
import os
import re
import sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                                  # zeo-hrms
FRONT = os.path.join(os.path.dirname(ROOT), 'zeo-frontend', 'hrms-project', 'src', 'app')
WORD = re.compile(r"(?<![\w$@{.#/\\'-])([A-Za-z][a-z]{3,})(?!['’\w(}\-/.]*[\w(}])(?!['’])")
ATTR = re.compile(r'\b(?:placeholder|title|label|tooltip|matTooltip|aria-label|alt|caption|hint)\s*=\s*"([^"{}]+)"')
TS_KEYS = re.compile(r"""\b(?:label|title|placeholder|text|caption|hint|help|header|tip|description|empty|confirm|subtitle)\s*:\s*(['"`])((?:(?!\1).){3,300})\1""")
PY = [re.compile(r"""\b(?:tr|_t|_tr|gettext|_)\(\s*(['"])((?:(?!\1).){3,400})\1"""),
      re.compile(r"""\b(?:verbose_name|help_text|verbose_name_plural)\s*=\s*(['"])((?:(?!\1).){3,400})\1"""),
      re.compile(r"""^\s*models\.\w+Field\(\s*(['"])((?:(?!\1).){3,120})\1""", re.M)]


def strip_code(s):
    s = re.sub(r'\{\{.*?\}\}|\$\{.*?\}|\{\d+\}|<[^>]+>|https?://\S+|\S+@\S+|`[^`]*`', ' ', s)
    return s


def captions():
    """(text, where) of every caption"""
    out = []
    p = os.path.join(ROOT, 'i18n', 'packs', 'ar.json')
    if os.path.exists(p):
        lf = os.path.join(HERE, 'caption_legacy_keys.txt')   # v1.107.2 old misspelt keys kept for saved data – the corrected key is there too
        legacy = {x.rstrip('\n') for x in open(lf, encoding='utf-8') if x.strip() and not x.startswith('#')} if os.path.exists(lf) else set()
        for k in json.load(open(p, encoding='utf-8')).get('terms', {}):
            if k not in legacy:
                out.append((k, 'ar.json'))
    for base, exts in ((FRONT, ('.html', '.ts')), (ROOT, ('.py',))):
        for dp, dn, fs in os.walk(base):
            dn[:] = [d for d in dn if d not in ('node_modules', 'migrations', '__pycache__', 'tests', 'tools', '.angular', 'assets', 'i18n')]
            for f in fs:
                if not f.endswith(exts) or f.endswith('.spec.ts'):
                    continue
                fp = os.path.join(dp, f)
                rel = os.path.relpath(fp, os.path.dirname(ROOT))
                try:
                    t = open(fp, encoding='utf-8', errors='replace').read()
                except OSError:
                    continue
                if f.endswith('.html'):
                    body = re.sub(r'<(script|style)[^>]*>.*?</\1>', ' ', t, flags=re.S | re.I)
                    body = re.sub(r'<!--.*?-->', ' ', body, flags=re.S)   # comments are not shown
                    for m in ATTR.finditer(body):
                        out.append((m.group(1), rel))
                    for m in re.finditer(r'>([^<>]{3,})<', body):
                        out.append((m.group(1), rel))
                elif f.endswith('.ts'):
                    for m in TS_KEYS.finditer(t):
                        out.append((m.group(2), rel))
                    for m in re.finditer(r'template:\s*`(.*?)`', t, flags=re.S):
                        for a in ATTR.finditer(m.group(1)):
                            out.append((a.group(1), rel))
                        for a in re.finditer(r'>([^<>]{3,})<', m.group(1)):
                            out.append((a.group(1), rel))
                else:
                    for rx in PY:
                        for m in rx.finditer(t):
                            out.append((m.group(2), rel))
    return out


UK_US = (('our', 'or'), ('ise', 'ize'), ('isation', 'ization'), ('ised', 'ized'), ('ising', 'izing'), ('yse', 'yze'), ('ysed', 'yzed'),
         ('tre', 'ter'), ('yre', 'ire'), ('ould', 'old'), ('ogue', 'og'), ('ence', 'ense'), ('ll', 'l'), ('ae', 'e'), ('ibre', 'iber'))
PREFIX = ('re', 'un', 'pre', 'non', 'sub', 'co', 'multi', 'self', 'auto', 'over', 'under', 'inter', 'de', 'mis', 'out')


def is_form_of(w, known):
    """a regular form of a word ZEO already uses or the dictionary knows: plural, British spelling, a prefix"""
    if w.endswith('s') and (w[:-1] in known or (w.endswith('es') and w[:-2] in known) or (w.endswith('ies') and w[:-3] + 'y' in known)):
        return True
    for uk, us in UK_US:
        if uk in w and w.replace(uk, us) in known:
            return True
    for p_ in PREFIX:
        if w.startswith(p_) and len(w) - len(p_) >= 4 and (w[len(p_):] in known or is_form_of(w[len(p_):], known) if w[len(p_):] != w else False):
            return True
    return False


def main():
    from spellchecker import SpellChecker
    sp = SpellChecker()
    extra = set()
    wf = os.path.join(HERE, 'caption_words.txt')
    if os.path.exists(wf):
        extra = {w.strip().lower() for w in open(wf, encoding='utf-8') if w.strip() and not w.startswith('#')}
    seen = Counter()
    where = defaultdict(set)
    for text, rel in captions():
        for w in WORD.findall(strip_code(text)):
            lw = w.lower()
            seen[lw] += 1
            if len(where[lw]) < 4:
                where[lw].add(rel)
    words = set(seen)
    unknown = {w for w in sp.unknown(words) if w not in extra}
    known_here = words - unknown
    typos, other = [], []
    dict_known = known_here | set(sp.word_frequency.dictionary.keys()) if hasattr(sp.word_frequency, 'dictionary') else known_here
    for w in sorted(unknown):
        if is_form_of(w, dict_known):
            continue
        cands = [c for c in (sp.candidates(w) or []) if c != w and c in known_here and seen[c] >= 3 and seen[c] > 3 * seen[w]]
        if cands:
            best = max(cands, key=lambda c: seen[c])
            typos.append({'word': w, 'suggest': best, 'count': seen[w], 'suggest_count': seen[best], 'where': sorted(where[w])})
        else:
            other.append({'word': w, 'count': seen[w], 'where': sorted(where[w])})
    rep = {'captions_words': len(words), 'typos': typos, 'unknown': other}
    if '--json' in sys.argv:
        json.dump(rep, open(sys.argv[sys.argv.index('--json') + 1], 'w'), indent=1)
    print(f'{len(words)} different words in the captions; {len(typos)} likely typos.')
    for t in typos:
        print(f"  {t['word']:<22} → {t['suggest']:<22} ({t['count']}×)  {', '.join(t['where'])}")
    if '--all' in sys.argv:
        print(f'\n{len(other)} other unknown words (names, codes, terms – add the good ones to tools/caption_words.txt):')
        for o in sorted(other, key=lambda x: -x['count']):
            print(f"  {o['word']:<22} {o['count']:>4}×  {', '.join(o['where'])}")
    return 1 if typos else 0


if __name__ == '__main__':
    sys.exit(main())
