"""Envío de logos reales validados, con reutilización de archivos de Telegram."""

from telegram import CallbackQuery, InlineKeyboardMarkup, InputFile, InputMediaDocument, InputMediaPhoto, LinkPreviewOptions, ReplyKeyboardRemove
from telegram.error import BadRequest

from .catalog_media import CatalogImages
from .catalog_ui import CatalogScreen


def unchanged(error: BadRequest) -> bool:
    return "message is not modified" in str(error).lower()


async def retire_keyboard(query: CallbackQuery) -> None:
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except BadRequest:
        pass


def invalid_html(error: BadRequest) -> bool:
    reason = str(error).casefold()
    return any(value in reason for value in ("can't parse entities", "cannot parse entities", "unsupported start tag", "unsupported tag"))


async def show_text(query: CallbackQuery, text: str, markup: InlineKeyboardMarkup, *, html_text: str | None = None):
    if not query.message:
        return
    options = dict(text=html_text if html_text is not None else text, reply_markup=markup, parse_mode="HTML" if html_text is not None else None,
                   link_preview_options=LinkPreviewOptions(is_disabled=True))
    if not getattr(query.message, "photo", None) and not getattr(query.message, "document", None):
        try:
            await query.edit_message_text(**options)
            return query.message
        except BadRequest as error:
            if unchanged(error):
                return query.message
            if html_text is not None and invalid_html(error):
                options.update(text=text, parse_mode=None)
                try:
                    await query.edit_message_text(**options)
                    return query.message
                except BadRequest as plain_error:
                    if unchanged(plain_error):
                        return query.message
    try:
        result = await query.message.reply_text(**options)
    except BadRequest as error:
        if options["parse_mode"] != "HTML" or not invalid_html(error):
            raise
        options.update(text=text, parse_mode=None)
        result = await query.message.reply_text(**options)
    await retire_keyboard(query)
    return result


async def reply_screen(message, screen: CatalogScreen, *, remove_reply_keyboard=False):
    """Una sola respuesta visible; alternativa íntegra solo ante rechazo explícito de HTML."""
    markup = ReplyKeyboardRemove() if remove_reply_keyboard else screen.markup
    if getattr(screen, 'qr_data', None) is not None:
        # El QR ya fue validado. Una sola foto; un timeout no permite reenviarla.
        return await message.reply_photo(photo=InputFile(screen.qr_data, filename=screen.qr_filename),
            caption=screen.html_text if screen.html_text is not None else screen.qr_caption,
            parse_mode='HTML' if screen.html_text is not None else None,
            reply_markup=markup, show_caption_above_media=False)
    if screen.document_text is not None:
        return await message.reply_document(document=description_file(screen), caption=screen.text,
                                            reply_markup=markup, parse_mode=None)
    text = screen.html_text if screen.html_text is not None else screen.text
    options = dict(reply_markup=markup, parse_mode="HTML" if screen.html_text is not None else None,
                   link_preview_options=LinkPreviewOptions(is_disabled=True))
    try:
        return await message.reply_text(text, **options)
    except BadRequest as error:
        if options["parse_mode"] != "HTML" or not invalid_html(error):
            raise
        options.update(parse_mode=None)
        return await message.reply_text(screen.text, **options)


def description_file(screen: CatalogScreen) -> InputFile:
    # Bytes en memoria: conserva incluso CRLF, espacios, símbolos y URLs originales.
    return InputFile(screen.document_text.encode("utf-8"), filename="descripcion-original.txt")


async def show_description_document(query: CallbackQuery, screen: CatalogScreen):
    if not query.message:
        return
    try:
        return await query.edit_message_media(media=InputMediaDocument(description_file(screen), caption=screen.text, parse_mode=None),
                                              reply_markup=screen.markup)
    except BadRequest as error:
        if unchanged(error):
            return query.message
    result = await reply_screen(query.message, screen)
    await retire_keyboard(query)
    return result


async def show_catalog(query: CallbackQuery, screen: CatalogScreen, images: CatalogImages):
    """Devuelve el mensaje mostrado cuando puede editarlo o necesita una respuesta nueva."""
    if screen.document_text is not None:
        return await show_description_document(query, screen)
    if screen.photo is None and screen.product_ref is None:
        return await show_text(query, screen.text, screen.markup, html_text=screen.html_text)
    asset = await images.get(screen.photo, screen.product_ref)
    if asset is None:
        return await show_text(query, screen.text, screen.markup, html_text=screen.html_text)
    cached_id = images.file_id(asset)
    current_photos = getattr(query.message, "photo", None) if query.message else None
    if cached_id and current_photos and current_photos[-1].file_id == cached_id:
        try:
            await query.edit_message_caption(caption=screen.text, reply_markup=screen.markup, parse_mode=None)
            return
        except BadRequest as error:
            if unchanged(error):
                return
            images.forget_file_id(asset)
            cached_id = None
    sources = (cached_id, None) if cached_id else (None,)
    for file_id in sources:
        media = file_id or InputFile(asset.data, filename="product.jpg")
        try:
            result = await query.edit_message_media(
                media=InputMediaPhoto(media=media, caption=screen.text, parse_mode=None),
                reply_markup=screen.markup,
            )
            images.remember(asset, result)
            return
        except BadRequest as error:
            if unchanged(error):
                return
            if file_id:
                images.forget_file_id(asset)
    if not query.message:
        return
    try:
        result = await query.message.reply_photo(
            photo=InputFile(asset.data, filename="product.jpg"),
            caption=screen.text, reply_markup=screen.markup, parse_mode=None,
        )
        images.remember(asset, result)
    except BadRequest:
        await show_text(query, screen.text, screen.markup)
        return
    await retire_keyboard(query)
