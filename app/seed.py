"""Mock data: fictional insurers, clients and auto policies. No real companies or people."""
from __future__ import annotations

from datetime import date

from sqlalchemy.orm import Session

from app.db import Client, Insurer, Policy

INSURERS = [
    {"id": "farol", "name": "Seguradora Farol (fictícia)", "claims_email": "sinistros@farol.example"},
    {"id": "ponteazul", "name": "Ponte Azul Seguros (fictícia)", "claims_email": "participacoes@ponteazul.example"},
    {"id": "horizonte", "name": "Mútua Horizonte (fictícia)", "claims_email": "auto@horizonte.example"},
]

RC = {"responsabilidade_civil": {"limit_eur": 6_450_000, "excess_eur": 0}}

CLIENTS = [
    # id, name, phone, email, policy
    ("c1", "Ana Ribeiro", "+351 910 000 001", "ana.ribeiro@example.com",
     dict(policy_number="FAR-1001", insurer_id="farol", vehicle_plate="AB-12-CD", vehicle_model="Renault Clio 2021",
          start_date=date(2026, 1, 1), end_date=date(2026, 12, 31), status="active",
          coverages={**RC, "danos_proprios": {"excess_eur": 300}, "quebra_vidros": {"excess_eur": 0},
                     "furto_roubo": {"excess_eur": 500}})),
    ("c2", "Bruno Carvalho", "+351 910 000 002", "bruno.carvalho@example.com",
     dict(policy_number="FAR-1002", insurer_id="farol", vehicle_plate="11-AA-22", vehicle_model="Seat Ibiza 2015",
          start_date=date(2026, 2, 1), end_date=date(2027, 1, 31), status="active", coverages={**RC})),
    ("c3", "Carla Mendes", "+351 910 000 003", "carla.mendes@example.com",
     dict(policy_number="PAZ-2001", insurer_id="ponteazul", vehicle_plate="34-BC-56", vehicle_model="Peugeot 208 2019",
          start_date=date(2026, 4, 1), end_date=date(2027, 3, 31), status="active",
          coverages={**RC, "quebra_vidros": {"excess_eur": 50}, "fenomenos_naturais": {"excess_eur": 250}})),
    ("c4", "Diogo Ferreira", "+351 910 000 004", "diogo.ferreira@example.com",
     dict(policy_number="PAZ-2002", insurer_id="ponteazul", vehicle_plate="AA-01-ZZ", vehicle_model="VW Golf 2020",
          start_date=date(2025, 7, 1), end_date=date(2026, 6, 30), status="active",
          coverages={**RC, "danos_proprios": {"excess_eur": 400}})),
    ("c5", "Eva Lopes", "+351 910 000 005", "eva.lopes@example.com",
     dict(policy_number="HOR-3001", insurer_id="horizonte", vehicle_plate="BX-77-QP", vehicle_model="Toyota Corolla 2023",
          start_date=date(2026, 1, 15), end_date=date(2027, 1, 14), status="active",
          coverages={**RC, "danos_proprios": {"excess_eur": 500}, "quebra_vidros": {"excess_eur": 0},
                     "furto_roubo": {"excess_eur": 500}, "fenomenos_naturais": {"excess_eur": 250}})),
    ("c6", "Filipe Sousa", "+351 910 000 006", "filipe.sousa@example.com",
     dict(policy_number="HOR-3002", insurer_id="horizonte", vehicle_plate="56-HJ-90", vehicle_model="BMW 320d 2018",
          start_date=date(2026, 5, 1), end_date=date(2027, 4, 30), status="active",
          coverages={**RC, "danos_proprios": {"excess_eur": 1000}})),
    ("c7", "Gabriela Pinto", "+351 910 000 007", "gabriela.pinto@example.com",
     dict(policy_number="FAR-1003", insurer_id="farol", vehicle_plate="CZ-45-LM", vehicle_model="Fiat 500 2022",
          start_date=date(2026, 3, 15), end_date=date(2027, 3, 14), status="active",
          coverages={**RC, "quebra_vidros": {"excess_eur": 0}})),
    ("c8", "Hugo Martins", "+351 910 000 008", "hugo.martins@example.com",
     dict(policy_number="PAZ-2003", insurer_id="ponteazul", vehicle_plate="89-TT-12", vehicle_model="Kia Ceed 2021",
          start_date=date(2026, 1, 1), end_date=date(2026, 12, 31), status="suspended",
          coverages={**RC, "danos_proprios": {"excess_eur": 300}})),
]


def seed(db: Session) -> None:
    """Idempotent: inserts mock data only if the clients table is empty."""
    if db.query(Client).count():
        return
    for ins in INSURERS:
        db.add(Insurer(**ins))
    for cid, name, phone, email, pol in CLIENTS:
        db.add(Client(id=cid, name=name, phone=phone, email=email))
        db.add(Policy(client_id=cid, **pol))
    db.commit()
