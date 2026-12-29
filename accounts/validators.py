def is_valid_cpf(value: str) -> bool:
    digits = [int(c) for c in str(value or '') if c.isdigit()]
    if len(digits) != 11 or len(set(digits)) == 1:
        return False
    for length in (9, 10):
        total = sum(d * (length + 1 - i) for i, d in enumerate(digits[:length]))
        check = (total * 10) % 11
        if check == 10:
            check = 0
        if check != digits[length]:
            return False
    return True
