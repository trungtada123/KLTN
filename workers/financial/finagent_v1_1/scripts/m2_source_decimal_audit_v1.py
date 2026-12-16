"""Durable B per-access audit prefix plus finally receipt; no secret values.

The existing GenerationGuard filesystem/network policy is retained. A process
termination can leave an unclosed prefix, which is reported and must never be
silently described as a complete invocation log.
"""
import json
import os
from pathlib import Path
import sys
import time

from run_citation_answer_v1 import GenerationGuard

class DurableGenerationGuard(GenerationGuard):
    def __init__(self,out,allowed,golds,journal):
        super().__init__(out,allowed,golds)
        self.journal_path=Path(journal)
        self.journal_path.parent.mkdir(parents=True,exist_ok=True)
        self._stream=self.journal_path.open('x',encoding='utf8',newline='\n')
        self._busy=False;self.sequence=0
        self.persist('INVOCATION_JOURNAL_OPENED')

    def persist(self,event):
        if self._busy:return
        self._busy=True
        try:
            self.sequence+=1
            row={'sequence':self.sequence,'event':event,'at_epoch':time.time(),
                'Gold_content_reads':self.gold_reads,'denied_events':list(self.denied),
                'checked_event_count':len(self.events),'last_checked_event':self.events[-1] if self.events else None,
                'FPT_opened':False,'scope':'PYTHON_ALLOWLIST_DURABLE_EVENT_PREFIX_NOT_OS_SANDBOX'}
            self._stream.write(json.dumps(row,ensure_ascii=False)+'\n')
            self._stream.flush();os.fsync(self._stream.fileno())
        finally:self._busy=False

    def install(self):
        def audit(event,args):
            if not self.active or self._busy:return
            audited=False
            try:
                if event=='open' and args and not isinstance(args[0],int):
                    audited=True;mode=str(args[1] or '');flags=args[2] if len(args)>2 else 0
                    self.check(args[0],any(x in mode for x in 'wax+') or bool(flags&(os.O_WRONLY|os.O_RDWR|os.O_CREAT)))
                elif event=='os.mkdir':audited=True;self.check(args[0],True)
                elif event in {'subprocess.Popen','os.system','os.remove','os.rename','os.rmdir','os.link','os.symlink'}:
                    audited=True;self.denied.append({'event':event});raise RuntimeError('GENERATION_PROCESS_MUTATION_DENIED')
                elif event in {'socket.connect','socket.getaddrinfo','socket.sendto','socket.sendmsg'} and not self.active_http:
                    audited=True;self.denied.append({'event':event});raise RuntimeError('GENERATION_NETWORK_BOUNDARY_DENIED')
            finally:
                if audited:self.persist(event)
        sys.addaudithook(audit)
        self.persist('GUARD_INSTALLED')

    def finish(self):
        self.persist('INVOCATION_FINALLY_CLOSED')
        self.active=False
        self._stream.close()

def verify_journal(path,receipt):
    lines=Path(path).read_text(encoding='utf8').splitlines()
    rows=[json.loads(line) for line in lines if line.strip()]
    if not rows or [x.get('sequence') for x in rows]!=list(range(1,len(rows)+1)):
        raise ValueError('M2_B_AUDIT: incomplete/noncontiguous durable journal')
    if any(x.get('Gold_content_reads')!=0 or x.get('denied_events') or x.get('FPT_opened') is not False for x in rows):
        raise ValueError('M2_B_AUDIT: source isolation violation')
    if rows[-1].get('event')!='INVOCATION_FINALLY_CLOSED' or receipt.get('invocation_closed') is not True:
        raise ValueError('M2_B_AUDIT: unclosed durable prefix requires explicit operations review')
    if receipt.get('journal_sequence')!=len(rows):raise ValueError('M2_B_AUDIT: receipt/journal mismatch')
    return {'status':'PASS_DURABLE_INVOCATION_JOURNAL','event_count':len(rows)}
