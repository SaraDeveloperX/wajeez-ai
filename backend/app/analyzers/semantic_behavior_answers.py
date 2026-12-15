"""Render only parser-owned operations, with exact node and guard citations.

This intentionally has no LLM fallback and no lexical/cardinality proof gate.
Runtime values, feasibility, external effects and unresolved dispatch are not
inferred from source text. Source expressions remain quoted, not paraphrased.
"""
from __future__ import annotations

import re


def render_semantic_behavior(question: str, chunks: list[dict], known_paths: set[str]) -> dict | None:
    primary = [c for c in chunks if c.get('behavior_primary') is True and c.get('semantic_program_slice')]
    if len(primary) != 1:
        return None
    chunk = primary[0]
    program = chunk['semantic_program_slice']
    path = chunk.get('file_path')
    if path not in known_paths or program.get('path') != path or program.get('primary') != chunk.get('symbol'):
        return None
    functions = program.get('functions') or []
    if not functions or functions[0]['symbol'] != program['primary']:
        return None
    arabic = bool(re.search(r'[\u0600-\u06ff]', re.sub(r'`[^`]*`', '', question)))
    lines = [
        ('العمليات المثبتة من بنية المصدر؛ القيم وقت التشغيل وآثار الاستدعاءات غير المحسومة ليست مستنتجة.' if arabic else
         'Verified source operations. Runtime values and unresolved call effects are not inferred.')
    ]
    evidence = []
    labels = ({'condition': 'اختبار شرط', 'return': 'تعبير الإرجاع', 'raise': 'تعليمة رفع استثناء',
               'mutation': 'تعليمة تعديل حالة', 'assignment': 'تعليمة إسناد', 'expression': 'تعبير',
               'definition': 'تعريف محلي', 'import': 'استيراد', 'unresolved': 'بنية غير محسومة'} if arabic else
              {'condition': 'Condition test', 'return': 'Return expression', 'raise': 'Raise/throw statement',
               'mutation': 'State write statement', 'assignment': 'Assignment statement', 'expression': 'Expression',
               'definition': 'Local definition', 'import': 'Import', 'unresolved': 'Unresolved construct'})
    def quote(value):
        # A repository string cannot escape the source-code span into prose.
        longest = max((len(s) for s in re.findall(r'`+', value)), default=0)
        fence = '`' * max(1, longest + 1)
        return fence + ' ' + value.replace('\r', ' ').replace('\n', ' ') + ' ' + fence

    for fn in functions:
        lines.append('\n' + quote(fn['symbol']))
        nodes = {n['id']: n for n in fn['nodes']}
        for node in fn['nodes']:
            span = node['range']
            if not (fn['range']['start_line'] <= span['start_line'] <= span['end_line'] <= fn['range']['end_line']):
                return None
            if node['kind'] == 'definition':
                # The nested body is not an effect of defining it.
                continue
            guard_text = []
            for guard in node['guards']:
                condition = nodes.get(guard['condition'])
                if condition is None: return None
                guard_text.append(quote(condition['text']) +
                                  ((' صادق' if guard['outcome'] else ' غير صادق') if arabic else
                                   (' is truthy' if guard['outcome'] else ' is falsy')))
                evidence.append(dict(file_path=path, symbol=fn['symbol'],
                                     line_start=condition['range']['start_line'], line_end=condition['range']['end_line'],
                                     source_type='semantic_program_node'))
            prefix = (('المسار: ' if arabic else 'Path: ') + ', '.join(guard_text) + '. ') if guard_text else ''
            lines.append('- ' + prefix + labels[node['kind']] + ': ' + quote(node['text']) +
                         f" ({path}:{span['start_line']}-{span['end_line']}).")
            evidence.append(dict(file_path=path, symbol=fn['symbol'], line_start=span['start_line'],
                                 line_end=span['end_line'], source_type='semantic_program_node'))
        if fn['normal_fallthrough']:
            lines.append('قد يصل المسار العادي إلى نهاية الدالة؛ لم تُثبت إمكانية الوصول وقت التشغيل.' if arabic else
                         'The normal-flow graph has an exit at the end of the body; runtime reachability is not established.')
            evidence.append(dict(file_path=path, symbol=fn['symbol'], line_start=fn['range']['start_line'],
                                 line_end=fn['range']['end_line'], source_type='semantic_program_node'))
    unresolved = program.get('unresolved') or []
    if unresolved:
        lines.append(('\nغير محسوم: ' if arabic else '\nUnresolved: ') + '; '.join(quote(s) for s in unresolved))
    # Normal CFGs do not prove arbitrary natural-language questions complete.
    lines.append('\n' + ('هذا عرض جزئي للعمليات؛ لا يثبت كل النتائج المطلوبة.' if arabic else
                         'This is a partial operation slice; it does not prove every requested outcome.'))
    return dict(answer='\n'.join(lines), evidence=tuple(evidence), complete=False)
