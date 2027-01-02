"""Los escenarios de la prueba de estrés: cuánto cae cada activo, en vez de todos lo mismo.

La caída uniforme trata igual a un dólar sintético que a un bitcoin. Aquí cada token pertenece a una
familia, y se mueve con ella:

1. **Histórico:** lo que hizo cada familia del 28-nov al 5-dic-2026 (``HISTORICO``).
2. **Todas las volátiles** caen a la vez. También cuando son la deuda: un token, un solo precio.
3. **Una sola familia** cae y las demás no. Y el ETH en staking se separa de ETH, que es lo que
   amenaza a quien lo tiene de garantía y debe WETH. El oráculo no lo ve.
4. **Una garantía estable pierde su paridad.** El oráculo no lo ve.
5. **cbBTC se separa de BTC.** El oráculo no lo ve.

Los cuatro últimos son hipotéticos: dicen qué pasaría, no con qué frecuencia.

Si el oráculo no lo ve, no se puede liquidar a nadie más, pero la garantía vale menos que lo que él
dice (``Escenario.real``). Mirado en los contratos el 2-ene-2027:

- El mercado de USDe tiene el precio fijo en 1 USDC. Los de mGLO, PRIME, wFalconX y savUSD leen un
  valor liquidativo o un tipo de cambio, no un precio de mercado.
- Los de cbBTC, como Aave, leen BTC/USD.
- Aave valora el ETH en staking con su tipo de cambio, y también los mercados contra WETH. No el de
  cbETH/USDC que más debe, que mira el precio de mercado: el 4-dic-2026 hubo liquidaciones por eso.

En lo demás se supone. Donde el oráculo sí lo vea, la pérdida es la misma, y su deuda está además en
riesgo.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

from vigia.cartera import Cambios

CBBTC = "cbb7c0000ab88b473b1f5afd9ef808440eed33bf"

EN_STAKING = (
    "2ae3f1ec7f1f5012cfeab0185bfc7aa3cf0dec22",  # cbETH
    "c1cba3fcea344f92d9239c08c0568f6f2f0ee452",  # wstETH
    "04c0599ae5a44757c0af6f9ec3b93da8976c150a",  # weETH
    "edfa23602d0ec14714057867a78d01e94176bea0",  # wrsETH
    "dbfefd2e8460a6ee4955a68582f85708baea60a3",  # superOETHb
    "7fcd174e80f264448ebee8c88a7c4476aaf58ea6",  # wsuperOETHb
    "b6fe221fe9eef5aba221c348ba20a1bf5e73624c",  # rETH
    "3a43aec53490cb9fa922847385d82fe25d0e9de7",  # yoETH
    "cb327b99ff831bf8223cced12b1338ff3aa322ff",  # bsdETH
    "2416092f143378750bb29b79ed961ab195cceea5",  # ezETH
)
"""ETH que rinde: siguen a ETH mientras se puedan cambiar por él."""

VOLATILES: Mapping[str, tuple[str, ...]] = {
    "BTC": (
        CBBTC,
        "ecac9c5f704e954931349da37f60e39f515c11c1",  # LBTC
        "93919784c523f39cacaa98ee0a9d96c3f32b593e",  # uniBTC
        "236aa50979d5f3de3bd1eeb40e81137f22ab794b",  # tBTC
    ),
    "ETH": (
        "4200000000000000000000000000000000000006",  # WETH
        *EN_STAKING,
        "7ba6f01772924a82d9626c126347a28299e98c98",  # msETH
    ),
    "SOL": (
        "311935cd80b76769bf2ecc9d8ab7635b2139cf82",  # SOL
        "97be14dd8f994a5364573bc035d85309e7cb34de",  # JitoSOL
    ),
    "AERO": (
        "3f5bf3edac59d650d8fdf9657a71f2f904a3a4ee",
        "940181a94a35a4569e4529a3cdfb74e38fd98631",
    ),
    "XRP": ("cb585250f852c6c6bf90434ab21a00f02833a4af",),
    "VVV": ("acfe6019ed1a7dc6f7b508c02d1b04ec88cc21bf",),
    "ZEC": ("b2000000000000000000008501b13360000cb2ec",),
    "ADA": ("cbada732173e39521cdbe8bf59a6dc85a9fc7b8c",),
    "DOGE": ("cbd06e5a2b0c65597161de254aa074e489deb510",),
    "HYPE": ("b200000000000000000000451d033a5000cb479e",),
    "LTC": ("cb17c9db87b595717c857a08468793f5bab6445f",),
    "AAVE": ("63706e401c06ac8513145b7687a14804d17f814b",),
    "oro": ("e904aea5e1b110c9174728fa2effc8aed19e98ef",),  # PAXG
}
"""Familia → sus tokens en Base, sin 0x. Los envueltos y los de staking, con su activo de base."""

ESTABLES: Mapping[str, str] = {
    "USDe": "5d3a1ff2b6bab83b63cd9ad0787074081a52ef34",
    "mGLO": "fcc9cc1209651ed8867332d6f664cf82743a2584",
    "wFalconX": "74854b7089281d6e45d33e204854d5bb450687ca",
    "PRIME": "91cea5ee73eed4fa2bede28c1f86128d725e523c",
    "sUSN": "34a2798d47b238a7cba9d87d49618dee6c4d999f",
    "savUSD": "a6ef20fe18cd529ca15a8a53a29d1832b1f848ff",
    "GRO": "3dcce9e05fc9c30a6a4e9fc1c0ec1ff15c16e0b5",
    "syzUSD": "a343e5053e26371909fb8a2e9b7b391a49e7d2fd",
    "PT-sjEUR": "17c8b7a23ddfe64c7cd0b3594dbed67c8c2e6eb5",
    "sjEUR": "89cc2a57223fa803852b6b4e65c6e376d49909f9",
    "USD3": "03bd1feb4b9be3d968d2cff39422da310a8b2f31",
    "PT-USD3": "d0a3fdc6c4d8c427dc57402c837f99942c65a7a8",
    "steakUSDC": "beefe94c8ad530842bfe7d8b397938ffc1cb83b2",
    "steakUSDC (2)": "beef0e0834849acc03f0089f01f4f1eeb06873c9",
    "gtusdcp": "050ce30b927da55177a4914ec73480238bad56f0",
    "yoUSD": "0000000f2eb9f69274678c76222b35eec7588a65",
    "mBASIS": "1c2757c1fef1038428b5bef062495ce94bbe92b2",
    "syrupUSDC": "660975730059246a68521a3e2fbd4740173100f5",
}
"""Garantías que deberían valer siempre más o menos lo mismo: dólares, euros y fondos."""

MONEDAS: Mapping[str, str] = {
    "USDC": "833589fcd6edb6e08f4c7c32d4f71b54bda02913",
    "USDbC": "d9aaec86b65d86f6a7b5b1b0c42ffa531710b6ca",
    "EURC": "60a3e35cc302bfa44cb288bc5a4f316fdb1adb42",
    "GHO": "6bb7a212910682dcfdbd5bcbb3e28fb4e8da10ee",
    "jEUR": "4154550f4db74dc38d1fe98e1f3f28ed6dad627d",
    "EURA": "a61beb4a3d02decb01039e378237032b351125b4",
    "MXNB": "f197ffc28c23e0309b5559e7a166f2c6164c80aa",
    "XSGD": "0a4c9cb2778ab3302996a34befcf9a8bc288c33b",
    "VCHF": "1fca74d9ef54a6ac80ffe7d3b14e76c4330fd5d8",
    "eUSD": "cfa3ef56d303ae4faaba0592388f19d7c3399fb4",
}
"""Lo que se pide prestado. No se mueven en ningún escenario, tampoco donde son garantía.

Basta un mercado de céntimos para que una moneda sea también garantía. Si no estuviera aquí, caería
como una volátil, y donde es la deuda eso quita riesgo.
"""

HISTORICO: Mapping[str, int] = {
    "BTC": -3_056,
    "ETH": -2_342,
    "SOL": -2_476,
    "AERO": -2_630,
    "XRP": -2_498,
    "VVV": -1_893,
    "ZEC": 421,
    "ADA": -2_209,
    "DOGE": -2_583,
    "HYPE": -1_234,
    "LTC": -2_847,
    "AAVE": -2_329,
    "oro": 274,
}
"""Cambio en puntos básicos del 28-nov al 5-dic-2026, las dos a las 13:10 UTC.

Son los 7 días en que más cayó BTC de aquella crisis, con cierres de velas de 5 minutos de Coinbase.
Binance da lo mismo con menos de 10 puntos básicos de diferencia, salvo VVV, que no lo tenía. Las
estables y las monedas se dejan quietas: USDC y USDe no se movieron y el euro bajó un 1 %.
"""


@dataclass(frozen=True)
class Escenario:
    nombre: str
    tipo: Literal["histórico", "hipotético"]
    cambios: Cambios
    """Lo que ve el oráculo."""
    real: Cambios | None = None
    """Lo que pasa de verdad, si el oráculo no lo ve."""


def _token(direccion: str) -> bytes:
    return bytes.fromhex(direccion)


_CONOCIDOS = frozenset(
    _token(t) for grupo in (*VOLATILES.values(), ESTABLES.values(), MONEDAS.values()) for t in grupo
)


def sin_clasificar(garantias: Iterable[bytes]) -> set[bytes]:
    """Las que no están en ninguna lista. Por prudencia, caen como las volátiles."""
    return set(garantias) - _CONOCIDOS


def _por_familia(caidas: Mapping[str, int]) -> dict[bytes, int]:
    return {_token(t): cambio for familia, cambio in caidas.items() for t in VOLATILES[familia]}


def historico(garantias: Iterable[bytes]) -> Escenario:
    """Las que no están clasificadas caen lo que BTC, que es lo que más cayó."""
    return Escenario(
        "28-nov a 5-dic-2026",
        "histórico",
        _por_familia(HISTORICO) | dict.fromkeys(sin_clasificar(garantias), HISTORICO["BTC"]),
    )


def todas_las_volatiles(garantias: Iterable[bytes], cambio: int) -> Escenario:
    return Escenario(
        "Todas las volátiles",
        "hipotético",
        _por_familia(dict.fromkeys(VOLATILES, cambio))
        | dict.fromkeys(sin_clasificar(garantias), cambio),
    )


def solo_una(cambio: int) -> list[Escenario]:
    """Uno por familia. Las que no están clasificadas no tienen el suyo."""
    return [
        Escenario(f"Solo {familia}", "hipotético", _por_familia({familia: cambio}))
        for familia in VOLATILES
    ]


def sin_que_se_vea(cambio: int) -> list[Escenario]:
    """Uno por garantía estable, el del ETH en staking y el de cbBTC."""
    casos: dict[str, tuple[str, ...]] = {
        f"{nombre} sin paridad": (t,) for nombre, t in ESTABLES.items()
    }
    casos["Staking, separado de ETH"] = EN_STAKING
    casos["cbBTC, separado de BTC"] = (CBBTC,)
    return [
        Escenario(nombre, "hipotético", {}, {_token(t): cambio for t in tokens})
        for nombre, tokens in casos.items()
    ]
