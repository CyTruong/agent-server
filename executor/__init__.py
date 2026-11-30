"""Executor: carries out AgentOffice's actions one at a time on paired PCs.

  protocol      messages of docs/EXECUTOR_PROTOCOL.md
  device        one PC behind an ESP32 (relay): screenshots, input, reading, pointing
  actions       the 8 skills (nhap, chon, tick, bam, phim, doc, cho, chup)
  session       a machine's run (phien): state, results, retries, stops
  office_client the WebSocket to AgentOffice (one per machine)
  office_http   pairing and image upload over HTTPS
  keystore      machine keys of the paired devices
  hub           wires the relay, the devices and their AgentOffice links
"""
