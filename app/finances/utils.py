from decimal import Decimal, ROUND_HALF_UP


def calcul_deduction(montant, pourcentage) -> tuple[Decimal, Decimal]:
    """
    Calcule la commission prélevée sur un montant.

    Le GNF n'a pas de subdivision : la commission est arrondie au franc près.

    Returns:
        tuple: (montant_apres_deduction, montant_preleve)
    """
    montant = Decimal(str(montant))
    pourcentage = Decimal(str(pourcentage))

    montant_preleve = (montant * pourcentage / Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    montant_preleve = min(max(montant_preleve, Decimal("0")), montant)

    return montant - montant_preleve, montant_preleve
