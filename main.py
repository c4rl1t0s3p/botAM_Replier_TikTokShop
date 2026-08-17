import json
import threading
import unicodedata
from collections import deque

import lark_oapi as lark
from lark_oapi.api.im.v1 import *
from lark_oapi.api.bitable.v1 import *
from lark_oapi.api.contact.v3 import GetUserRequest


# Identificadores de la Base/tabla de Bitable donde se registran las incidencias.
BITABLE_APP_TOKEN = "V9s4bHJKNaGsEBsJR6BmqrLiyOb"
BITABLE_TABLE_ID = "tblI6DuJlnuytce1"

# Nombres de los campos en la tabla de Bitable. Deben coincidir exactamente
# (mayúsculas/minúsculas incluidas) con los campos creados en la Base.
FIELD_ID_REQUEST = "idRequest"
FIELD_MENSAJE = "mensaje"
FIELD_QUIEN_PREGUNTO = "quien_pregunto"
FIELD_CLASIFICACION_AUTOMATICA = "clasificacion_automatica"
FIELD_RESPUESTA_GENERADA = "respuesta_generada"
FIELD_ESTADO = "estado"

ESTADO_NUEVO = "Nuevo"

# Reglas de clasificación: se evalúan en orden y gana la primera categoría
# cuyas palabras clave aparezcan en el mensaje (ya normalizado, sin acentos).
CATEGORY_RULES = [
    (
        "DNR",
        [
            "no recibio",
            "no le llego",
            "no llego el pedido",
            "no llego el paquete",
            "dnr",
        ],
    ),
    (
        "Manifest",
        [
            "manifiesto",
            "manifest",
            "prueba de entrega",
            "handover",
            "sello del carrier",
            "firma del carrier",
            "documento de entrega",
            "prueba de handover",
        ],
    ),
    (
        "Order status not updated",
        [
            # Requiere mención explícita de entrega/handover al carrier —
            # "sin actualización" sin ese contexto cae en Aging & Loss.
            "entrego al carrier",
            "entregue al carrier",
            "entrego el paquete al carrier",
            "carrier pero no se actualiza",
            "carrier pero el estado",
            "status not updated",
            "reclamo logistico",
            "claim brt",
            "brt",
        ],
    ),
    (
        "Weight/Charge",
        [
            "peso volumetrico",
            "peso declarado",
            "dimensiones",
            "discrepancia de peso",
            "peso cobrado",
            "volumetrico",
        ],
    ),
    (
        "Settlement/Charge",
        [
            "liquidacion",
            "settlement",
            "cobro financiero",
            "ajuste de pago",
            "deduccion",
            "deducciones",
        ],
    ),
    (
        "Aging & Loss",
        [
            "demorado",
            "demora",
            "atascado",
            "atascada",
            "en transito",
            "sin movimiento",
            "sin actualizacion",
            "sin actualizar",
            "no actualiza",
            "sin novedades",
            "sin update",
            "no update",
            "posible perdida",
            "paquete perdido",
            "aging",
            "loss",
            "retraso",
            "extraviado",
        ],
    ),
    (
        "Buyer Support",
        [
            "comprador pregunta",
            "help center",
            "soporte comprador",
            "buyer support",
            "el comprador quiere",
            "consulta del comprador",
        ],
    ),
]

RESPONSE_TEMPLATES = {
    "Aging & Loss": """Hola! Gracias por contactar :)

Según su mensaje, podemos englobar la incidencia como: "Aging & Loss".
Le asignamos el requestID "{request_id}".

Esta categoría aplica cuando el paquete presenta una incidencia en el flujo de seguimiento/envío, por ejemplo demora prolongada, falta de actualización, tránsito extendido o posible pérdida.

Algún miembro de nuestro equipo analizará la petición con la información disponible. Si el caso requiere validar entrega al carrier o iniciar revisión logística, puede ser necesario aportar evidencia de handover/manifiesto.""",
    "Order status not updated": """Hola! Gracias por contactar :)

Según su mensaje, podemos englobar la incidencia como: "Order status not updated".
Le asignamos el requestID "{request_id}".

Esta categoría aplica cuando el Seller indica que el paquete fue entregado al carrier, pero el estado del pedido aún no se refleja correctamente en sistema.

Algún miembro de nuestro equipo analizará la petición. Para revisar este tipo de caso, especialmente si implica claim con BRT, será necesario contar con evidencia de handover válida.""",
    "DNR": """Hola! Gracias por contactar :)

Según su mensaje, podemos englobar la incidencia como: "DNR".
Le asignamos el requestID "{request_id}".

Esta categoría aplica cuando el comprador indica que no recibió el pedido, aunque el sistema muestra el paquete como entregado.

TikTok revisará la información disponible del envío. En este tipo de casos, el Seller no debe realizar ninguna acción adicional hasta que exista una actualización del caso.""",
    "Manifest": """Hola! Gracias por contactar :)

Según su mensaje, podemos englobar la incidencia como: "Manifest".
Le asignamos el requestID "{request_id}".

Esta categoría aplica cuando la consulta está relacionada con manifiesto, prueba de handover o documentación de entrega al carrier.

Recordatorio: el manifiesto no se descarga desde Seller Center y TikTok no lo proporciona. El Seller debe generarlo incluyendo order ID, tracking, total de paquetes, fecha y firma/sello del Seller y del carrier. Un documento sin firma/sello del carrier no se considera evidencia válida.""",
    "Weight/Charge": """Hola! Gracias por contactar :)

Según su mensaje, podemos englobar la incidencia como: "Weight/Charge".
Le asignamos el requestID "{request_id}".

Esta categoría aplica cuando la consulta está relacionada con peso, dimensiones, peso volumétrico o discrepancias en el cálculo del cobro logístico.

El cálculo se basa en el mayor valor entre peso volumétrico, peso real y peso declarado. El peso volumétrico se calcula como: largo x ancho x alto / 6000.""",
    "Settlement/Charge": """Hola! Gracias por contactar :)

Según su mensaje, podemos englobar la incidencia como: "Settlement/Charge".
Le asignamos el requestID "{request_id}".

Esta categoría aplica cuando la consulta está relacionada con liquidaciones, cobros financieros, ajustes, deducciones o pagos.

Para este tipo de consultas, el equipo de logística no tiene visibilidad completa sobre liquidaciones o cobros financieros. La revisión debe canalizarse con Soporte Cliente.""",
    "Buyer Support": """Hola! Gracias por contactar :)

Según su mensaje, podemos englobar la incidencia como: "Buyer Support".
Le asignamos el requestID "{request_id}".

Esta categoría aplica cuando la consulta corresponde al comprador o requiere soporte desde el lado buyer.

En estos casos, el comprador debe contactar al Help Center de TikTok para recibir soporte sobre su pedido.""",
    "Other": """Hola! Gracias por contactar :)

Según su mensaje, no podemos englobar la incidencia con claridad dentro de las categorías principales, por lo que la registramos como: "Other".
Le asignamos el requestID "{request_id}".

Algún miembro de nuestro equipo analizará la petición y, si es necesario, solicitará más información para poder clasificarla correctamente.""",
}


def normalize_text(text: str) -> str:
    stripped = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return stripped.lower()


def classify_message(text: str) -> str:
    normalized = normalize_text(text)
    for category, keywords in CATEGORY_RULES:
        if any(keyword in normalized for keyword in keywords):
            return category
    return "Other"


def extract_field_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return "".join(
            segment.get("text", "") if isinstance(segment, dict) else str(segment)
            for segment in value
        )
    return str(value)


def get_sender_name(open_id: str) -> str:
    request = (
        GetUserRequest.builder().user_id(open_id).user_id_type("open_id").build()
    )
    response = client.contact.v3.user.get(request)
    if response.success() and response.data and response.data.user:
        return response.data.user.name or open_id
    return open_id


def fetch_request_id(record_id: str) -> str:
    # El Auto Number lo calcula Bitable en el servidor: la respuesta de "crear
    # registro" no lo trae, hay que releer el registro con automatic_fields.
    request = (
        GetAppTableRecordRequest.builder()
        .app_token(BITABLE_APP_TOKEN)
        .table_id(BITABLE_TABLE_ID)
        .record_id(record_id)
        .automatic_fields(True)
        .build()
    )
    response = client.bitable.v1.app_table_record.get(request)
    if not response.success():
        raise Exception(
            f"client.bitable.v1.app_table_record.get failed, code: {response.code}, msg: {response.msg}, log_id: {response.get_log_id()}"
        )
    return extract_field_text(response.data.record.fields.get(FIELD_ID_REQUEST))


def create_incident_record(mensaje: str, quien_pregunto: str, clasificacion: str) -> tuple:
    request = (
        CreateAppTableRecordRequest.builder()
        .app_token(BITABLE_APP_TOKEN)
        .table_id(BITABLE_TABLE_ID)
        .request_body(
            AppTableRecord.builder()
            .fields(
                {
                    FIELD_MENSAJE: mensaje,
                    FIELD_QUIEN_PREGUNTO: quien_pregunto,
                    FIELD_CLASIFICACION_AUTOMATICA: clasificacion,
                    FIELD_ESTADO: ESTADO_NUEVO,
                }
            )
            .build()
        )
        .build()
    )
    response = client.bitable.v1.app_table_record.create(request)
    if not response.success():
        raise Exception(
            f"client.bitable.v1.app_table_record.create failed, code: {response.code}, msg: {response.msg}, log_id: {response.get_log_id()}"
        )

    record_id = response.data.record.record_id
    request_id = fetch_request_id(record_id)
    return record_id, request_id


def update_incident_response(record_id: str, respuesta: str) -> None:
    request = (
        UpdateAppTableRecordRequest.builder()
        .app_token(BITABLE_APP_TOKEN)
        .table_id(BITABLE_TABLE_ID)
        .record_id(record_id)
        .request_body(
            AppTableRecord.builder()
            .fields({FIELD_RESPUESTA_GENERADA: respuesta})
            .build()
        )
        .build()
    )
    response = client.bitable.v1.app_table_record.update(request)
    if not response.success():
        raise Exception(
            f"client.bitable.v1.app_table_record.update failed, code: {response.code}, msg: {response.msg}, log_id: {response.get_log_id()}"
        )


def send_reply(data: P2ImMessageReceiveV1, text: str) -> None:
    content = json.dumps({"text": text})
    if data.event.message.chat_type == "p2p":
        request = (
            CreateMessageRequest.builder()
            .receive_id_type("chat_id")
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(data.event.message.chat_id)
                .msg_type("text")
                .content(content)
                .build()
            )
            .build()
        )
        response = client.im.v1.message.create(request)
        if not response.success():
            raise Exception(
                f"client.im.v1.message.create failed, code: {response.code}, msg: {response.msg}, log_id: {response.get_log_id()}"
            )
    else:
        request: ReplyMessageRequest = (
            ReplyMessageRequest.builder()
            .message_id(data.event.message.message_id)
            .request_body(
                ReplyMessageRequestBody.builder()
                .content(content)
                .msg_type("text")
                .build()
            )
            .build()
        )
        response: ReplyMessageResponse = client.im.v1.message.reply(request)
        if not response.success():
            raise Exception(
                f"client.im.v1.message.reply failed, code: {response.code}, msg: {response.msg}, log_id: {response.get_log_id()}"
            )


# Feishu reenvía el evento (a los ~20s y ~5min) si el handler tarda en
# devolver el control. Como procesamos el mensaje (clasificar, escribir en
# Bitable, responder) puede tardar varios segundos, delegamos ese trabajo a
# un hilo aparte para que el handler regrese al instante, y además
# deduplicamos por event_id como cinturón de seguridad ante reintentos.
_seen_event_ids = deque(maxlen=1000)
_seen_event_ids_set = set()
_seen_lock = threading.Lock()


def is_duplicate_event(event_id: str) -> bool:
    with _seen_lock:
        if event_id in _seen_event_ids_set:
            return True
        if len(_seen_event_ids) == _seen_event_ids.maxlen:
            oldest = _seen_event_ids.popleft()
            _seen_event_ids_set.discard(oldest)
        _seen_event_ids.append(event_id)
        _seen_event_ids_set.add(event_id)
        return False


def handle_message(data: P2ImMessageReceiveV1) -> None:
    if data.event.message.message_type != "text":
        send_reply(
            data,
            "解析消息失败，请发送文本消息\nparse message failed, please send text message",
        )
        return

    mensaje = json.loads(data.event.message.content)["text"]
    quien_pregunto = get_sender_name(data.event.sender.sender_id.open_id)
    clasificacion = classify_message(mensaje)

    record_id, request_id = create_incident_record(mensaje, quien_pregunto, clasificacion)
    respuesta = RESPONSE_TEMPLATES[clasificacion].format(request_id=request_id)

    send_reply(data, respuesta)
    update_incident_response(record_id, respuesta)


# 注册接收消息事件，处理接收到的消息。
# Register event handler to handle received messages.
# https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message/events/receive
def do_p2_im_message_receive_v1(data: P2ImMessageReceiveV1) -> None:
    event_id = data.header.event_id if data.header else None
    if event_id and is_duplicate_event(event_id):
        return
    threading.Thread(target=handle_message, args=(data,), daemon=True).start()


# 注册事件回调
# Register event handler.
event_handler = (
    lark.EventDispatcherHandler.builder("", "")
    .register_p2_im_message_receive_v1(do_p2_im_message_receive_v1)
    .build()
)


# 创建 LarkClient 对象，用于请求OpenAPI, 并创建 LarkWSClient 对象，用于使用长连接接收事件。
# Create LarkClient object for requesting OpenAPI, and create LarkWSClient object for receiving events using long connection.
client = lark.Client.builder().app_id(lark.APP_ID).app_secret(lark.APP_SECRET).build()
wsClient = lark.ws.Client(
    lark.APP_ID,
    lark.APP_SECRET,
    event_handler=event_handler,
    log_level=lark.LogLevel.DEBUG,
)


def main():
    #  启动长连接，并注册事件处理器。
    #  Start long connection and register event handler.
    wsClient.start()


if __name__ == "__main__":
    main()
