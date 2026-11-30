"""Generate synthetic (fictional) Declaração Amigável documents used by the evals.

    python -m evals.make_fixtures
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).parent / "fixtures"
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_B = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

CIRCUMSTANCES = [
    "1 estava estacionado / parado", "2 saía de um estacionamento", "3 entrava num estacionamento",
    "4 saía de um parque / caminho particular", "5 entrava numa rotunda", "6 circulava numa rotunda",
    "7 embateu na traseira do outro veículo", "8 circulava na mesma fila, mas a velocidade inferior",
    "9 mudava de fila", "10 ultrapassava", "11 virava à direita", "12 virava à esquerda",
    "13 fazia marcha-atrás", "14 não respeitou um sinal de prioridade ou semáforo vermelho",
    "15 estava parado no semáforo",
]


def _font(size: int, bold: bool = False):
    try:
        return ImageFont.truetype(FONT_B if bold else FONT, size)
    except OSError:
        return ImageFont.load_default()


def draw_da(data: dict) -> Image.Image:
    W, H = 1240, 1754  # A4 @150dpi
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    d.text((W // 2, 50), "DECLARAÇÃO AMIGÁVEL DE ACIDENTE AUTOMÓVEL", font=_font(34, True), fill="black", anchor="mm")
    d.text((W // 2, 92), "(documento fictício para testes)", font=_font(18), fill="gray", anchor="mm")
    y = 130
    for label, val in [("1. Data do acidente", data["date"]), ("Hora", data["time"]), ("2. Local", data["place"]),
                       ("3. Feridos, mesmo ligeiros", data["injuries"]), ("4. Testemunhas", data["witnesses"])]:
        d.text((60, y), f"{label}: ", font=_font(22, True), fill="black")
        d.text((420, y), val, font=_font(22), fill="navy")
        y += 40
    y += 10
    colw = (W - 120) // 2
    for i, key in enumerate(["A", "B"]):
        v = data[key]
        x = 60 + i * (colw + 0)
        d.rectangle([x, y, x + colw - 10, y + 520], outline="blue" if key == "A" else "goldenrod", width=3)
        d.text((x + 15, y + 12), f"VEÍCULO {key}", font=_font(26, True), fill="blue" if key == "A" else "goldenrod")
        yy = y + 60
        for label, val in [("Tomador / Segurado", v["name"]), ("Matrícula", v["plate"]), ("Marca / Modelo", v["model"]),
                           ("Companhia de seguros", v["insurer"]), ("N.º apólice", v["policy"]),
                           ("Condutor", v["driver"]), ("Danos visíveis", v["damage"])]:
            d.text((x + 15, yy), label, font=_font(17), fill="gray")
            d.text((x + 15, yy + 22), val, font=_font(21), fill="navy")
            yy += 64
    y += 545
    d.text((60, y), "12. CIRCUNSTÂNCIAS (assinale com X)", font=_font(22, True), fill="black")
    y += 40
    for c in CIRCUMSTANCES:
        n = int(c.split()[0])
        a = "X" if n in data["circ_A"] else " "
        b = "X" if n in data["circ_B"] else " "
        d.rectangle([60, y, 84, y + 24], outline="blue", width=2)
        d.text((66, y - 1), a, font=_font(20, True), fill="navy")
        d.text((110, y), c, font=_font(19), fill="black")
        d.rectangle([W - 110, y, W - 86, y + 24], outline="goldenrod", width=2)
        d.text((W - 104, y - 1), b, font=_font(20, True), fill="navy")
        y += 34
    d.text((60, y + 10), "A", font=_font(20, True), fill="blue")
    d.text((W - 104, y + 10), "B", font=_font(20, True), fill="goldenrod")
    y += 60
    d.text((60, y), "14. Observações: " + data["notes"], font=_font(19), fill="navy")
    y += 60
    d.text((60, y), "15. Assinaturas:   Condutor A: " + data["A"]["driver"] + "  (assinado)", font=_font(19), fill="black")
    d.text((60, y + 32), "                          Condutor B: " + data["B"]["driver"] + "  (assinado)", font=_font(19),
           fill="black")
    return img


DA_EVA = {
    "date": "23/11/2026", "time": "18:40", "place": "Rotunda da Boavista, Porto", "injuries": "Não",
    "witnesses": "Não", "notes": "Veículo B entrou na rotunda sem ceder a passagem.",
    "A": {"name": "Eva Lopes", "plate": "BX-77-QP", "model": "Toyota Corolla", "insurer": "Mútua Horizonte",
          "policy": "HOR-3001", "driver": "Eva Lopes", "damage": "Porta traseira direita amolgada"},
    "B": {"name": "Rui Tavares", "plate": "22-XY-33", "model": "Opel Corsa", "insurer": "Ponte Azul Seguros",
          "policy": "PAZ-9876", "driver": "Rui Tavares", "damage": "Para-choques frontal"},
    "circ_A": {6}, "circ_B": {5, 14},
}

DA_BRUNO = {
    "date": "24/11/2026", "time": "08:15", "place": "Av. da Liberdade x R. Castilho, Lisboa", "injuries": "Não",
    "witnesses": "Sim - Marta Silva", "notes": "Veículo B embateu na traseira de A parado no semáforo.",
    "A": {"name": "Bruno Carvalho", "plate": "11-AA-22", "model": "Seat Ibiza", "insurer": "Seguradora Farol",
          "policy": "FAR-1002", "driver": "Bruno Carvalho", "damage": "Para-choques traseiro e mala"},
    "B": {"name": "Teresa Nunes", "plate": "45-QR-67", "model": "Renault Megane", "insurer": "Mútua Horizonte",
          "policy": "HOR-5555", "driver": "Teresa Nunes", "damage": "Capô e farol esquerdo"},
    "circ_A": {15}, "circ_B": {7},
}


def main() -> None:
    OUT.mkdir(exist_ok=True)
    draw_da(DA_EVA).save(OUT / "da_eva_rotunda.pdf", "PDF", resolution=150)
    img = draw_da(DA_BRUNO)
    img.convert("L").resize((930, 1316)).save(OUT / "da_bruno_traseira.jpg", "JPEG", quality=80)
    print("written:", sorted(p.name for p in OUT.iterdir()))


if __name__ == "__main__":
    main()
