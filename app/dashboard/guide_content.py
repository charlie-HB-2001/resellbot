"""Textos de la guía. La misma explicación sale en «Cómo funciona» y en «Ayuda» de cada página."""

from __future__ import annotations

from dataclasses import dataclass

import streamlit as st

from app.domain.models import Recommendation

GUIDE = "Cómo funciona"

# Una frase por resultado: la usan la guía y el detalle sencillo de una oportunidad.
RESULT_MEANINGS = {
    Recommendation.REVIEW: "Tiene buena pinta. Compruébala tú antes de comprar.",
    Recommendation.WATCH: "Todavía no. Espera a un precio mejor o a tener más datos.",
    Recommendation.DISCARD: "No compensa con este precio y estos gastos.",
    Recommendation.INSUFFICIENT_DATA: "Faltan datos para saberlo.",
}


@dataclass(frozen=True, slots=True)
class PageGuide:
    purpose: str
    steps: tuple[str, ...]
    remember: str
    pro: tuple[str, ...] = ()  # lo que solo se ve en el modo Pro


PAGES = {
    "Resumen": PageGuide(
        "Cómo vas, de un vistazo: el dinero que tienes para comprar, el que está metido en "
        "productos y lo que has ganado.",
        (
            "En el modo Sencillo, haz lo que diga «Tu siguiente paso», si aparece.",
            "Si sale «Pendiente de ti», hay un pedido, un cobro, una devolución o stock parado.",
        ),
        "Solo cuenta como beneficio lo vendido **y cobrado**.",
        (
            "«Resultado financiero» pone lo cobrado al lado de lo estimado, sin mezclarlos.",
            "«Calidad de los datos» dice si tus precios son recientes o antiguos.",
        ),
    ),
    "Fichas": PageGuide(
        "La cuenta de un par, talla por talla, y tus propias fichas listas para publicar.",
        (
            "Elige tu talla y lo que quieres gastar.",
            "Mira la etiqueta: «Compensa», «Muy justo» o «No compensa».",
            "Lee cuánto quedaría y lo máximo que pagar.",
            "Abre «Talla por talla»: el mismo par puede salir bien en una y mal en otra.",
            "En «Tus fichas», crea la de un par que hayas visto y publícala en tu canal.",
            "A los 30 días, apunta a cuánto se vende: así sabes si acertaste.",
        ),
        "Los ejemplos llevan precios publicados en diciembre de 2026. No se actualizan.",
    ),
    "Calculadora": PageGuide(
        "Saber en un momento si una compra sale a cuenta. Pensada para usarla en la tienda.",
        (
            "Escribe lo que cuesta y por cuánto la venderías.",
            "Elige dónde la venderías y añade los envíos. La comisión ya está puesta.",
            "Mira cuánto pagar como máximo. Si la tienda pide más, déjalo pasar.",
        ),
        "No guarda nada. Debajo tienes un convertidor de tallas.",
        ("Puedes pedir un ROI y ver el precio máximo para conseguirlo en cada plataforma.",),
    ),
    "Oportunidades": PageGuide(
        "Compara lo que te costaría un producto con las ventas que has guardado y te dice si "
        "merece la pena.",
        (
            "En «Calcular oportunidad», elige el producto y escribe tus gastos.",
            "Pulsa «Calcular» y lee el resultado con sus motivos.",
            "Abre una de la lista para ver el precio máximo y los riesgos.",
        ),
        "Es una estimación con tus datos: si hay pocas ventas o son viejas, fíate menos.",
        (
            "Filtros, orden y descarga de la lista.",
            "Tres escenarios de venta, puntuación por partes y los precios usados.",
            "En simulación, anotar «Compraría» o «No compraría» para ver después si acertabas.",
        ),
    ),
    "Producto": PageGuide(
        "La ficha de cada producto: sus tallas y los precios que has ido guardando.",
        (
            "En «Añadir datos», crea el producto con la talla que te interesa, o pega una lista.",
            "Anota los precios de uno en uno o pega varios de golpe.",
            "En «Precios» ves cómo han ido. En «Datos» puedes descartar uno mal escrito.",
            "¿Lo has visto en una tienda? En «Resumen» te dice qué talla deja más.",
            "En «Resumen», pon a qué precio quieres que te avise de una talla.",
        ),
        "Una **venta completada** es dinero que alguien pagó. Un **anuncio** es solo lo que piden.",
        (
            "«Comparar» pone cada talla con su precio en cada plataforma.",
            "«Importar un CSV» carga muchos precios desde una hoja de cálculo.",
        ),
    ),
    "Lanzamientos": PageGuide(
        "Una agenda de las próximas salidas, con lo confirmado separado de los rumores.",
        (
            "Añade primero la fuente: de dónde sacas la fecha.",
            "Crea el lanzamiento y marca si es un rumor, una fecha esperada o confirmada.",
        ),
        "Las fechas las anotas tú. Comprueba siempre la página oficial.",
    ),
    "Inventario": PageGuide(
        "Lo que has comprado y todavía no has vendido.",
        (
            "Mira qué lleva más tiempo parado: sale lo primero.",
            "Abre una y escribe el envío para ver el precio mínimo al que venderla.",
            "«Preparar el anuncio» te da el texto y el precio que pedir.",
            "Pulsa «Registrar anuncio o venta» cuando la publiques o la vendas.",
        ),
        "Una compra aparece aquí cuando la marcas como «Recibida».",
        ("Filtros, antigüedad por tramos y descarga de los lotes.",),
    ),
    "Operaciones": PageGuide(
        "Tu cuaderno de compras y ventas.",
        (
            "¿Ya tienes cosas en casa? Pégalas todas en «Apuntar varias compras de una lista».",
            "«Registrar una compra» cuando ya la hayas hecho en la tienda.",
            "«Cambiar el estado de una compra» cuando te llegue.",
            "«Registrar un anuncio o una venta» y, al recibir el dinero, marcarla como cobrada.",
        ),
        "Si te equivocas, usa «Corregir»: guarda el valor anterior y el motivo.",
        (
            "«Por meses» y «Qué te deja más» resumen lo que has ganado.",
            "«Estimado y real» compara lo previsto con lo que pasó.",
            "«Devoluciones» y «Costes» listan el detalle de cada operación.",
        ),
    ),
    "Vender": PageGuide(
        "Cuánto pedir por lo que tienes y el texto del anuncio, para pegarlo donde vendas.",
        (
            "Escribe lo que te costó, lo que quieres ganar y dónde lo vendes.",
            "Si te hacen una oferta, escríbela: te dice cuánto te quedaría.",
            "Rellena el anuncio y copia el título y la descripción.",
            "Desde «Inventario», «Preparar el anuncio» lo trae casi todo escrito.",
        ),
        "No guarda ni publica nada. Cuando lo vendas, apúntalo en «Operaciones».",
    ),
    "Backtesting": PageGuide(
        "Comprueba con datos del pasado cuánto se habría equivocado ResellBot.",
        (
            "Elige un producto con ventas guardadas de varias semanas y escribe tus costes.",
            "Pulsa «Simular» y mira el error medio de precio.",
        ),
        "Con pocos casos no demuestra nada, y acertar en el pasado no garantiza el futuro.",
    ),
    "Tarifas": PageGuide(
        "Lo que se queda cada plataforma cuando vendes.",
        (
            "Pulsa «Añadir estas tarifas» para empezar con StockX, GOAT y Vinted.",
            "Para otra plataforma, busca la comisión en su página oficial.",
            "Anótala aquí con la fecha en que la miraste.",
        ),
        "Una vez guardada, la usan la Calculadora, Oportunidades e Inventario.",
        ("«Probar una tarifa» calcula lo que te quedaría de una venta de ejemplo.",),
    ),
    "Ajustes": PageGuide(
        "Las claves, los avisos y el presupuesto, sin abrir ningún archivo.",
        (
            "Elige si lo que apuntas es de práctica o real.",
            "Pega la clave de cada servicio, guárdala y pulsa «Probar».",
            "Pon cuánto dinero quieres dedicar y qué parte no se toca.",
            "Si tienes canal, abre la calculadora del bot a tus seguidores.",
            "Elige otra carpeta, como OneDrive, para tus copias. Aquí también se restauran.",
        ),
        "Solo se puede cambiar en el equipo donde está instalado. Las claves no se vuelven a "
        "enseñar.",
    ),
    "Fuentes y sistema": PageGuide(
        "La sala de máquinas: tareas automáticas, Telegram, conexiones de precios y copias.",
        (
            "Mira si algo sale con errores y sigue el consejo que lo acompaña.",
            "Ejecuta una tarea a mano si no quieres esperar.",
            "Descarga una copia de tus datos de vez en cuando.",
        ),
        "Las tareas automáticas solo funcionan con el programador en marcha en tu equipo.",
    ),
}

WORDS = {
    "Beneficio": "Lo que te queda después de restar todo: compra, envíos, comisión y otros gastos.",
    "Beneficio estimado": "Lo que ganarías si se cumple el cálculo. Todavía no es dinero.",
    "Beneficio realizado": "Lo ganado de verdad, con la venta completada y cobrada. En el modo "
    "Sencillo, «Has ganado».",
    "Capital comprometido": "Dinero que ya has gastado y no ha vuelto: pedidos, stock y ventas sin "
    "cobrar. En el modo Sencillo, «Tienes invertido».",
    "Capital disponible": "Tu presupuesto menos lo comprometido y la reserva. En el modo Sencillo, "
    "«Puedes gastar».",
    "Comisión": "La parte de la venta que se queda la plataforma.",
    "Condición": "Si el producto es nuevo o usado. Sus precios no se mezclan.",
    "Confianza": "Lo fiables que son los datos de un cálculo: baja, media o alta.",
    "CSV": "Un archivo de tabla que se abre y se guarda con Excel.",
    "Datos DEMO": "Productos y precios inventados para probar. No sirven para decidir.",
    "Escenario conservador": "La cuenta con un precio de venta de los más bajos y más gastos. En "
    "el modo Sencillo se llama «si se vende barato».",
    "Escenario base": "La cuenta con el precio de venta central. En el modo Sencillo se llama «si "
    "se vende como siempre».",
    "Lote": "Las unidades de una misma compra que tienes en stock.",
    "Marketplace": "La web donde vendes, como StockX, GOAT o Vinted.",
    "Mediana": "El precio que queda en medio al ordenarlos todos. Una venta rarísima no la mueve.",
    "Precio pedido": "Lo que alguien pide en un anuncio. Puede que nadie lo pague.",
    "Puja": "Lo que alguien ofrece pagar.",
    "Puntuación": "De 0 a 100, para ordenar oportunidades. No es la probabilidad de ganar.",
    "Reserva por devoluciones": "Una parte de cada venta que se aparta en la cuenta por si te "
    "devuelven el producto.",
    "ROI": "Lo que ganas por cada 100 € que metes. Un ROI del 20 % son 20 € por cada 100 €.",
    "SKU": "El código del modelo que pone el fabricante. Suele estar en la caja.",
    "Variante": "Una talla concreta de un producto, con su color si hace falta.",
    "Venta completada": "Una venta que se hizo de verdad. Es el dato que más vale.",
}


@dataclass(frozen=True, slots=True)
class Question:
    question: str
    answer: str


QUESTIONS = (
    Question(
        "¿ResellBot compra o vende por mí?",
        "No, nunca. Hace cuentas y lleva el registro. Compras y vendes tú, en las tiendas y webs "
        "de siempre.",
    ),
    Question(
        "¿Qué cambia entre Sencillo y Pro?",
        "Solo cuánto se enseña. Los datos y los cálculos son los mismos, y puedes cambiar arriba "
        "cuando quieras. Sencillo esconde Lanzamientos, Backtesting y Fuentes y sistema, y deja "
        "lo principal en las demás páginas.",
    ),
    Question(
        "¿Qué es SIMULACIÓN?",
        "Un modo para practicar: lo que registras se guarda aparte y no se mezcla con lo real. "
        "No tiene que ver con Sencillo y Pro. Para anotar operaciones reales, "
        "cámbialo en «Ajustes», en el panel de tu equipo.",
    ),
    Question(
        "¿De dónde salen los precios?",
        "De lo que anotes tú o importes, y de StockX, GOAT o Packet si has puesto sus claves en "
        "tu equipo. Sin claves, esas conexiones están apagadas.",
    ),
    Question(
        "¿Por qué me salen «Datos insuficientes»?",
        "Faltan ventas completadas recientes de esa talla, o has dejado vacío algún gasto. El "
        "detalle dice qué falta. Si un gasto no existe, escribe 0.",
    ),
    Question(
        "¿Por qué mi compra no aparece en Inventario?",
        "Porque aún no está como «Recibida». Cámbiala en Operaciones, en «Cambiar el estado de "
        "una compra».",
    ),
    Question(
        "He vendido y el beneficio no sube",
        "Falta marcar la venta como completada y cobrada, al registrarla o después, en "
        "Operaciones > Ventas > «Actualizar una venta».",
    ),
    Question(
        "He anotado algo mal",
        "Una compra o una venta se arregla en Operaciones > Corregir. Un precio, en Producto > "
        "Datos: márcalo y descártalo.",
    ),
    Question(
        "Estoy en la tienda y quiero saber si merece la pena",
        "Si sabes a cuánto se vende, usa la Calculadora. Si el producto ya está guardado y tienes "
        "Telegram, escribe a tu bot el SKU y la talla, como `DD1391-100 42`: te dice a cuánto se "
        "vende y cuánto pagar como mucho. Con el precio de la tienda, `DD1391-100 120€`, te dice "
        "qué deja cada talla.",
    ),
    Question(
        "¿Cómo lo actualizo?",
        "El panel de tu equipo avisa cuando hay una versión nueva. En Windows, pulsa «Actualizar» "
        "en «Ajustes». Tus datos y tus claves se conservan.",
    ),
    Question(
        "¿Se incluyen los impuestos?",
        "Los que pagas al comprar, sí, si los anotas. Los de tu beneficio, no: consúltalo con "
        "una gestoría.",
    ),
    Question(
        "¿Se pueden perder mis datos?",
        "En tu equipo se guardan en disco, y se hace una copia al día que puedes restaurar en "
        "«Ajustes». En la app "
        "publicada en internet se borran cuando se reinicia: úsala solo para probar.",
    ),
)


def show_page_guide(title: str, *, simple: bool) -> None:
    guide = PAGES[title]
    st.markdown(f"**Para qué sirve.** {guide.purpose}")
    st.markdown("**Qué hacer aquí**")
    st.markdown("\n".join(f"{i}. {step}" for i, step in enumerate(guide.steps, 1)))
    st.markdown(f"**Recuerda.** {guide.remember}")
    if guide.pro:
        st.markdown("**En el modo Pro, además**" if simple else "**Más detalle**")
        st.markdown("\n".join(f"- {item}" for item in guide.pro))
