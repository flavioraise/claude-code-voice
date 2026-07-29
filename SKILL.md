---
name: v
description: Detta il prompt a voce in italiano; viene tradotto in inglese e usato come richiesta. Da invocare solo esplicitamente con /v.
disable-model-invocation: true
allowed-tools: Bash(python ${CLAUDE_SKILL_DIR}/dictate.py*)
---

L'utente ha dettato la richiesta seguente a voce in italiano. Whisper l'ha
tradotta in inglese in locale, quindi il testo puo' contenere piccole
imprecisioni di trascrizione (soprattutto su nomi di file, comandi e termini
tecnici).

Richiesta dettata:

!`python ${CLAUDE_SKILL_DIR}/dictate.py`

Trattala come il prompt dell'utente per questo turno e rispondi normalmente.

- Se il testo e' `[nessun parlato rilevato]`, `[dettatura annullata]` o un altro
  messaggio tra parentesi quadre che segnala un errore, non inventare una
  richiesta: dillo in una riga e fermati.
- Se un termine tecnico sembra palesemente trascritto male ma il senso è chiaro,
  interpretalo e procedi; se invece cambia cosa devi fare, chiedi conferma prima
  di agire.
