# -*- coding: utf-8 -*-
# © 2017 Edson Bernardino, ITK Soft
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
# Classe para geração de PDF da DANFE a partir de xml etree.fromstring
#
# Atualizado conforme a NT 2026.010 v1.00 - "DANFE Reforma Tributária"
# (IBS / CBS / IS). Implementa o leiaute de referência principal (retrato).

import math
import os
import re
from datetime import datetime, timedelta
from io import BytesIO
from xml.sax.saxutils import escape

import pytz
from reportlab.graphics import renderPDF
from reportlab.graphics.barcode import code128
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib import utils
from reportlab.lib.colors import black, gray
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm, mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Image, Paragraph

NFE = "{http://www.portalfiscal.inf.br/nfe}"


def chunks(cString, nLen):
    for start in range(0, len(cString), nLen):
        yield cString[start : start + nLen]


def format_cnpj_cpf(value):
    value = (value or "").strip()
    if not value:
        return ""
    if len(value) < 12:  # CPF
        cValue = "%s.%s.%s-%s" % (value[:-8], value[-8:-5], value[-5:-2], value[-2:])
    else:
        cValue = "%s.%s.%s/%s-%s" % (
            value[:-12],
            value[-12:-9],
            value[-9:-6],
            value[-6:-2],
            value[-2:],
        )
    return cValue


def format_cep(value):
    value = (value or "").strip()
    if len(value) == 8:
        return "%s-%s" % (value[:5], value[5:])
    return value


def getdateByTimezone(cDateUTC, timezone=None):
    """
    Esse método trata a data recebida de acordo com o timezone do
    usuário. O seu retorno é dividido em duas partes:
    1) A data em si;
    2) As horas;
    :param cDateUTC: string contendo as informações da data
    :param timezone: timezone do usuário do sistema
    :return: data e hora convertidos para a timezone do usuário
    """

    # Aqui cortamos a informação do timezone da string (+03:00)
    dt = cDateUTC[0:19]

    # Verificamos se a string está completa (data + hora + timezone)
    if timezone and len(cDateUTC) == 25:

        # tz irá conter informações da timezone contida em cDateUTC
        tz = cDateUTC[19:25]
        tz = int(tz.split(":")[0])

        dt = datetime.strptime(dt, "%Y-%m-%dT%H:%M:%S")

        # dt agora será convertido para o horario em UTC
        dt = dt - timedelta(hours=tz)

        # tzinfo passará a apontar para <UTC>
        dt = pytz.utc.localize(dt)

        # valor de dt é convertido para a timezone do usuário
        dt = timezone.normalize(dt)
        dt = dt.strftime("%Y-%m-%dT%H:%M:%S")

    cDt = dt[0:10].split("-")
    cDt.reverse()
    return "/".join(cDt), dt[11:16]


def format_number(cNumber, decimals=2):
    if cNumber:
        # Vírgula para a separação de milhar e N casas decimais
        cNumber = "{:,.{d}f}".format(float(cNumber), d=decimals)
        return cNumber.replace(",", "X").replace(".", ",").replace("X", ".")
    return ""


def format_number_flex(cNumber, min_dec=2, max_dec=4):
    """Formata mostrando entre min_dec e max_dec casas (remove zeros à direita
    além do mínimo). Usado em quantidades, valores unitários e alíquotas."""
    if not cNumber:
        return ""
    texto = "{:,.{d}f}".format(float(cNumber), d=max_dec)
    inteiro, dec = texto.split(".")
    dec = dec.rstrip("0").ljust(min_dec, "0")
    return inteiro.replace(",", ".") + "," + dec


def format_percent(cNumber):
    valor = format_number_flex(cNumber, 2, 4)
    return valor + "%" if valor else ""


def tagtext(oNode=None, cTag=None):
    try:
        xpath = ".//{http://www.portalfiscal.inf.br/nfe}%s" % (cTag)
        cText = oNode.find(xpath).text or ""
    except Exception:
        cText = ""
    return cText


def findtag(oNode=None, cTag=None):
    if oNode is None:
        return None
    return oNode.find(".//%s%s" % (NFE, cTag))


def hastag(oNode=None, cTag=None):
    return findtag(oNode, cTag) is not None


def texto_para_paragraph(texto):
    """Prepara texto livre do XML (ex.: infCpl) para o Paragraph do reportlab:
    converte <br>, <br/>, <br /> e quebras de linha em quebra de linha e
    escapa o restante (&, <, >), evitando erro de parser e tags impressas."""
    partes = re.split(r"<\s*br\s*/?\s*>|\r\n|\n|\r", texto or "", flags=re.I)
    return "<br/>".join(escape(p.strip()) for p in partes)


def wrap_width(text, font, size, max_mm):
    """Quebra o texto em linhas que caibam em max_mm milímetros."""
    max_pt = max_mm * mm
    lines = []
    for paragraph in str(text or "").splitlines() or [""]:
        current = ""
        for word in paragraph.split():
            # palavra maior que a largura disponível: quebra por caractere
            while pdfmetrics.stringWidth(word, font, size) > max_pt:
                n = len(word)
                while n > 1 and pdfmetrics.stringWidth(word[:n], font, size) > max_pt:
                    n -= 1
                if current:
                    lines.append(current)
                    current = ""
                lines.append(word[:n])
                word = word[n:]
            candidate = (current + " " + word).strip()
            if pdfmetrics.stringWidth(candidate, font, size) <= max_pt:
                current = candidate
            else:
                lines.append(current)
                current = word
        if current:
            lines.append(current)
    return lines


REGIME_TRIBUTACAO = {
    "1": "1 - SIMPLES NACIONAL",
    "2": "2 - SIMPLES NACIONAL - EXCESSO DE SUBLIMITE DE RECEITA BRUTA",
    "3": "3 - REGIME NORMAL",
    "4": "4 - MEI - MICROEMPREENDEDOR INDIVIDUAL",
}


def get_image(path, width=1 * cm):
    img = utils.ImageReader(path)
    iw, ih = img.getSize()
    aspect = ih / float(iw)
    return Image(path, width=width, height=(width * aspect))


class danfe(object):
    # --- Parâmetros de leiaute (mm) ---
    ALTURA_LINHA = 6.5  # altura de uma linha de campos dos blocos de totais
    ADIC_ALTURA = 44  # título + quadro de "Dados Adicionais" (fixo no rodapé)
    STEP_ITEM = 2.4  # passo entre linhas na tabela de produtos
    TOPO_ITEM = 1.6  # folga entre o topo da linha do item e a 1ª linha de texto
    # Larguras das colunas da tabela de produtos (soma = 190mm):
    # Descrição | CST/CFOP | QTD/UN | VLR UNIT | VLR TOTAL | Bases | Alíquotas | Tributos
    COLS_ITEM = [40, 11, 17, 16, 17, 28, 26, 35]
    MAX_DUPLICATAS = 12
    # Campos facultativos (NT 2026.010 item 4.4): True = só imprime a linha se
    # algum campo dela existir no XML com valor diferente de zero.
    OCULTAR_FACULTATIVOS_ZERADOS = False

    def __init__(
        self,
        sizepage=A4,
        list_xml=None,
        recibo=True,
        orientation="portrait",
        logo=None,
        cce_xml=None,
        timezone=None,
        exibir_cod_produto=False,
    ):

        path = os.path.join(os.path.dirname(__file__), "fonts")
        pdfmetrics.registerFont(
            TTFont("NimbusSanL-Regu", os.path.join(path, "NimbusSanL Regular.ttf"))
        )
        pdfmetrics.registerFont(
            TTFont("NimbusSanL-Bold", os.path.join(path, "NimbusSanL Bold.ttf"))
        )
        self.width = 210  # 21 x 29,7cm
        self.height = 297
        self.nLeft = 10
        self.nRight = 10
        self.nTop = 7
        self.nBottom = 8
        self.nlin = self.nTop
        self.logo = logo
        self.exibir_cod_produto = exibir_cod_produto
        self.oFrete = {
            "0": "0 - Remetente (CIF)",
            "1": "1 - Destinatário (FOB)",
            "2": "2 - Terceiros",
            "3": "3 - Próprio Remetente",
            "4": "4 - Próprio Destinatário",
            "9": "9 - Sem Transporte",
        }

        self.oPDF_IO = BytesIO()
        if orientation == "landscape":
            raise NameError("Rotina não implementada")
        else:
            size = sizepage
        self.pagesize = size

        self.canvas = canvas.Canvas(self.oPDF_IO, pagesize=size)
        self.canvas.setTitle("DANFE")
        self.canvas.setStrokeColor(black)

        self.NrPages = 1
        self.Page = 1

        for oXML in list_xml:
            itens = self._preparar_itens(oXML)

            # 1ª passada (canvas descartável): só para descobrir o nº de folhas
            canvas_real = self.canvas
            self.canvas = canvas.Canvas(BytesIO(), pagesize=size)
            self.NrPages = 1
            total_folhas = self._renderizar_nfe(oXML, itens, recibo, timezone)
            self.canvas = canvas_real

            # 2ª passada: gera o PDF definitivo com "FOLHA x/N" correto
            self.NrPages = total_folhas
            self._renderizar_nfe(oXML, itens, recibo, timezone)

        if cce_xml:
            for xml in cce_xml:
                self._generate_cce(cce_xml=xml, oXML=oXML, timezone=timezone)
                self.newpage()
        self.canvas.save()

    # ------------------------------------------------------------------
    # Fluxo principal
    # ------------------------------------------------------------------
    def _renderizar_nfe(self, oXML, itens, recibo, timezone):
        """Desenha uma NF-e completa e retorna o número de folhas usadas."""
        self.Page = 1
        self.nlin = self.nTop

        if recibo:
            self.recibo_entrega(oXML=oXML, timezone=timezone)

        self.ide_emit(oXML=oXML, timezone=timezone)
        self.destinatario(oXML=oXML, timezone=timezone)
        self.entrega_retirada(oXML=oXML, timezone=timezone)

        oXML_cobr = findtag(oXML, "cobr")
        if oXML_cobr is not None:
            self.faturas(oXML=oXML_cobr, timezone=timezone)

        self.totais_produtos_nota(oXML=oXML)
        self.totais_icms_ipi(oXML=oXML)
        self.totais_ibs_cbs_is(oXML=oXML)
        self.calculo_issqn(oXML=oXML)
        self.transportes(oXML=oXML)

        # "Dados Adicionais" (+ QR Code) ficam fixos no rodapé da 1ª folha e a
        # tabela de produtos ocupa todo o espaço que sobrar acima deles.
        y_adic = self.height - self.nBottom - self.ADIC_ALTURA
        index = self.produtos(itens=itens, index=0, max_y=y_adic - 2.5)
        self.adicionais(oXML=oXML, y=y_adic)

        # Gera o restante das folhas
        while index < len(itens):
            self.newpage()
            self.ide_emit(oXML=oXML, timezone=timezone)
            index = self.produtos(
                itens=itens,
                index=index,
                max_y=self.height - self.nBottom,
                forcar=True,
            )

        folhas = self.Page
        self.newpage()
        return folhas

    # ------------------------------------------------------------------
    # Cabeçalho: identificação do emitente / DANFE / chave de acesso
    # ------------------------------------------------------------------
    def ide_emit(self, oXML=None, timezone=None):
        elem_infNFe = findtag(oXML, "infNFe")
        elem_protNFe = findtag(oXML, "protNFe")
        elem_emit = findtag(oXML, "emit")
        elem_ide = findtag(oXML, "ide")
        elem_evento = findtag(oXML, "infEvento")

        cChave = elem_infNFe.attrib.get("Id")[3:]
        barcode128 = code128.Code128(cChave, barHeight=10 * mm, barWidth=0.25 * mm)
        larg = self.width - self.nLeft - self.nRight

        self.canvas.setLineWidth(0.5)
        self.rect(self.nLeft, self.nlin + 1, self.nLeft + 75, 32)
        self.rect(self.nLeft + 115, self.nlin + 1, larg - 115, 39)

        self.hline(self.nLeft + 85, self.nlin + 1, 125)

        self.rect(self.nLeft + 116, self.nlin + 15, larg - 117, 6)

        # Natureza/Protocolo + IE/IE ST/CNPJ + CRT/Tipo de regime IBS-CBS
        self.rect(self.nLeft, self.nlin + 33, larg, 21)
        self.hline(self.nLeft, self.nlin + 40, self.width - self.nRight)
        self.hline(self.nLeft, self.nlin + 47, self.width - self.nRight)
        self.vline(self.nLeft + 50, self.nlin + 40, 7)
        self.vline(self.nLeft + 105, self.nlin + 40, 7)
        self.vline(self.nLeft + 105, self.nlin + 47, 7)

        # Labels
        self.canvas.setFont("NimbusSanL-Bold", 12)
        self.stringcenter(self.nLeft + 98, self.nlin + 5, "DANFE")
        self.stringcenter(
            self.nLeft + 109, self.nlin + 19.5, tagtext(oNode=elem_ide, cTag="tpNF")
        )
        self.canvas.setFont("NimbusSanL-Bold", 8)
        cNF = tagtext(oNode=elem_ide, cTag="nNF")
        cNF = "{0:011,}".format(int(cNF)).replace(",", ".")
        self.stringcenter(self.nLeft + 100, self.nlin + 25, "Nº %s" % (cNF))

        self.stringcenter(
            self.nLeft + 100,
            self.nlin + 29,
            "SÉRIE %s" % (tagtext(oNode=elem_ide, cTag="serie")),
        )
        cPag = "FOLHA %s/%s" % (str(self.Page), str(self.NrPages))
        self.stringcenter(self.nLeft + 100, self.nlin + 32, cPag)
        self.canvas.setFont("NimbusSanL-Regu", 6)
        self.string(self.nLeft + 86, self.nlin + 8, "Documento Auxiliar da")
        self.string(self.nLeft + 86, self.nlin + 10.5, "Nota Fiscal Eletrônica")
        self.string(self.nLeft + 86, self.nlin + 16, "0 - Entrada")
        self.string(self.nLeft + 86, self.nlin + 19, "1 - Saída")
        self.rect(self.nLeft + 105, self.nlin + 15, 8, 6)

        self.stringcenter(
            self.nLeft + 152,
            self.nlin + 25,
            "Consulte a autenticidade no portal nacional da NF-e",
        )
        self.stringcenter(
            self.nLeft + 152,
            self.nlin + 28,
            "www.nfe.fazenda.gov.br/portal ou no site da SEFAZ autorizadora",
        )
        self.canvas.setFont("NimbusSanL-Regu", 5)
        self.string(self.nLeft + 117, self.nlin + 16.7, "CHAVE DE ACESSO")
        self.string(self.nLeft + 116, self.nlin + 2.7, "CONTROLE DO FISCO")

        self.string(self.nLeft + 1, self.nlin + 34.7, "NATUREZA DA OPERAÇÃO")
        self.string(
            self.nLeft + 116, self.nlin + 34.7, "PROTOCOLO DE AUTORIZAÇÃO DE USO"
        )
        self.string(self.nLeft + 1, self.nlin + 41.7, "INSCRIÇÃO ESTADUAL")
        self.string(
            self.nLeft + 51,
            self.nlin + 41.7,
            "INSCRIÇÃO ESTADUAL DO SUBSTITUTO TRIBUTÁRIO",
        )
        self.string(self.nLeft + 106, self.nlin + 41.7, "CNPJ / CPF")
        # NT 2026.010 item 4.2
        self.string(self.nLeft + 1, self.nlin + 48.7, "CÓDIGO DO REGIME TRIBUTÁRIO")
        self.string(
            self.nLeft + 106,
            self.nlin + 48.7,
            "TIPO DE REGIME DE APURAÇÃO DO IBS E DA CBS",
        )

        # Conteúdo campos
        barcode128.drawOn(
            self.canvas, (self.nLeft + 111.5) * mm, (self.height - self.nlin - 14) * mm
        )
        self.canvas.setFont("NimbusSanL-Bold", 6)
        nW_Rect = (self.width - self.nLeft - self.nRight - 117) / 2
        self.stringcenter(
            self.nLeft + 116.5 + nW_Rect, self.nlin + 19.5, " ".join(chunks(cChave, 4))
        )  # Chave
        self.canvas.setFont("NimbusSanL-Regu", 8)
        cDt, cHr = getdateByTimezone(
            tagtext(oNode=elem_protNFe, cTag="dhRecbto"), timezone
        )
        cProtocolo = tagtext(oNode=elem_protNFe, cTag="nProt")
        cDt = cProtocolo + " - " + cDt + " " + cHr
        nW_Rect = (self.width - self.nLeft - self.nRight - 110) / 2
        self.stringcenter(self.nLeft + 115 + nW_Rect, self.nlin + 38.7, cDt)
        self.canvas.setFont("NimbusSanL-Regu", 8)
        self.string(
            self.nLeft + 1, self.nlin + 38.7, tagtext(oNode=elem_ide, cTag="natOp")
        )
        self.string(self.nLeft + 1, self.nlin + 46, tagtext(oNode=elem_emit, cTag="IE"))
        self.string(
            self.nLeft + 51, self.nlin + 46, tagtext(oNode=elem_emit, cTag="IEST")
        )
        self.string(
            self.nLeft + 106,
            self.nlin + 46,
            format_cnpj_cpf(
                tagtext(oNode=elem_emit, cTag="CNPJ")
                or tagtext(oNode=elem_emit, cTag="CPF")
            ),
        )
        crt = tagtext(oNode=elem_emit, cTag="CRT")
        self.string(self.nLeft + 1, self.nlin + 53, REGIME_TRIBUTACAO.get(crt, crt))
        # "Tipo de Regime de Apuração do IBS e da CBS": campo reservado. Não
        # imprimir conteúdo enquanto a tag/ID não for publicada em NT futura.

        styleNome = ParagraphStyle(
            "emit_nome",
            fontName="NimbusSanL-Bold",
            fontSize=10,
            leading=12,
            alignment=TA_CENTER,
        )
        styleEnd = ParagraphStyle(
            "emit_end",
            fontName="NimbusSanL-Regu",
            fontSize=7,
            leading=10,
            alignment=TA_CENTER,
        )

        # Razão Social emitente
        P = Paragraph(escape(tagtext(oNode=elem_emit, cTag="xNome")), styleNome)
        w, h = P.wrap(55 * mm, 40 * mm)
        P.drawOn(
            self.canvas,
            (self.nLeft + 30) * mm,
            (self.height - self.nlin - ((4.3 * h + 12) / 12)) * mm,
        )

        if self.logo:
            img = get_image(self.logo, width=2 * cm)
            img.drawOn(
                self.canvas, (self.nLeft + 5) * mm, (self.height - self.nlin - 22) * mm
            )

        # Endereço: "Rua, nº - compl. – Bairro" / "Cidade/UF – CEP" / "Fone"
        linha1 = tagtext(oNode=elem_emit, cTag="xLgr")
        if tagtext(oNode=elem_emit, cTag="nro"):
            linha1 += ", " + tagtext(oNode=elem_emit, cTag="nro")
        if tagtext(oNode=elem_emit, cTag="xCpl"):
            linha1 += " - " + tagtext(oNode=elem_emit, cTag="xCpl")
        if tagtext(oNode=elem_emit, cTag="xBairro"):
            linha1 += " – " + tagtext(oNode=elem_emit, cTag="xBairro")
        linha2 = tagtext(oNode=elem_emit, cTag="xMun")
        if tagtext(oNode=elem_emit, cTag="UF"):
            linha2 += "/" + tagtext(oNode=elem_emit, cTag="UF")
        if tagtext(oNode=elem_emit, cTag="CEP"):
            linha2 += " – CEP " + format_cep(tagtext(oNode=elem_emit, cTag="CEP"))
        linha3 = ""
        if tagtext(oNode=elem_emit, cTag="fone"):
            linha3 = "Fone: " + tagtext(oNode=elem_emit, cTag="fone")
        cEnd = "<br />".join(escape(x) for x in (linha1, linha2, linha3) if x)

        P = Paragraph(cEnd, styleEnd)
        w, h = P.wrap(55 * mm, 30 * mm)
        P.drawOn(
            self.canvas, (self.nLeft + 30) * mm, (self.height - self.nlin - 33) * mm
        )

        # Homologação
        if tagtext(oNode=elem_ide, cTag="tpAmb") == "2":
            self.canvas.saveState()
            self.canvas.rotate(90)
            self.canvas.setFont("Times-Bold", 40)
            self.canvas.setFillColorRGB(0.57, 0.57, 0.57)
            self.string(self.nLeft + 65, 449, "SEM VALOR FISCAL")
            self.canvas.restoreState()

        # Cancelado
        if tagtext(oNode=elem_evento, cTag="cStat") in ("135", "155"):
            self.canvas.saveState()
            self.canvas.rotate(45)
            self.canvas.setFont("NimbusSanL-Bold", 60)
            self.canvas.setFillColorRGB(1, 0.2, 0.2)
            self.string(self.nLeft + 80, 275, "CANCELADO")
            self.canvas.restoreState()

        self.nlin += 55

    # ------------------------------------------------------------------
    # Destinatário / Remetente
    # ------------------------------------------------------------------
    def destinatario(self, oXML=None, timezone=None):
        elem_ide = findtag(oXML, "ide")
        elem_dest = findtag(oXML, "dest")
        nMr = self.width - self.nRight

        self.nlin += 1

        self.canvas.setFont("NimbusSanL-Bold", 7)
        self.string(self.nLeft + 1, self.nlin + 1, "DESTINATÁRIO / REMETENTE")
        self.rect(self.nLeft, self.nlin + 2, self.width - self.nLeft - self.nRight, 20)
        self.vline(nMr - 25, self.nlin + 2, 20)
        self.hline(self.nLeft, self.nlin + 8.66, self.width - self.nLeft)
        self.hline(self.nLeft, self.nlin + 15.32, self.width - self.nLeft)
        self.vline(nMr - 70, self.nlin + 2, 6.66)
        self.vline(nMr - 53, self.nlin + 8.66, 6.66)
        self.vline(nMr - 99, self.nlin + 8.66, 6.66)
        self.vline(nMr - 90, self.nlin + 15.32, 6.66)
        self.vline(nMr - 102, self.nlin + 15.32, 6.66)
        self.vline(nMr - 136, self.nlin + 15.32, 6.66)
        # Labels/Fields
        self.canvas.setFont("NimbusSanL-Regu", 5)
        self.string(self.nLeft + 1, self.nlin + 3.7, "NOME / RAZÃO SOCIAL")
        self.string(nMr - 69, self.nlin + 3.7, "CNPJ / CPF")
        self.string(nMr - 24, self.nlin + 3.7, "DATA DE EMISSÃO")
        self.string(self.nLeft + 1, self.nlin + 10.3, "ENDEREÇO")
        self.string(nMr - 98, self.nlin + 10.3, "BAIRRO / DISTRITO")
        self.string(nMr - 52, self.nlin + 10.3, "CEP")
        self.string(nMr - 24, self.nlin + 10.3, "DATA DE ENTRADA / SAÍDA")
        self.string(self.nLeft + 1, self.nlin + 17.1, "MUNICÍPIO")
        self.string(nMr - 135, self.nlin + 17.1, "FONE / FAX")
        self.string(nMr - 101, self.nlin + 17.1, "UF")
        self.string(nMr - 89, self.nlin + 17.1, "INSCRIÇÃO ESTADUAL")
        self.string(nMr - 24, self.nlin + 17.1, "HORA DE SAÍDA")
        # Conteúdo campos
        self.canvas.setFont("NimbusSanL-Regu", 8)
        self.string(
            self.nLeft + 1, self.nlin + 7.5, tagtext(oNode=elem_dest, cTag="xNome")
        )
        cnpj_cpf = format_cnpj_cpf(
            tagtext(oNode=elem_dest, cTag="CNPJ") or tagtext(oNode=elem_dest, cTag="CPF")
        )
        self.string(nMr - 69, self.nlin + 7.5, cnpj_cpf)
        cDt, cHr = getdateByTimezone(tagtext(oNode=elem_ide, cTag="dhEmi"), timezone)
        self.string(nMr - 24, self.nlin + 7.7, cDt)
        cDt, cHr = getdateByTimezone(tagtext(oNode=elem_ide, cTag="dhSaiEnt"), timezone)
        self.string(nMr - 24, self.nlin + 14.3, cDt)  # Dt saída
        self.string(nMr - 24, self.nlin + 21.1, cHr)  # Hora saída
        cEnd = (
            "%s, %s %s"
            % (
                tagtext(oNode=elem_dest, cTag="xLgr"),
                tagtext(oNode=elem_dest, cTag="nro"),
                tagtext(oNode=elem_dest, cTag="xCpl"),
            )
        ).strip()
        if len(cEnd) > 52:
            self.canvas.setFont("NimbusSanL-Regu", 6)
            self.string(self.nLeft + 1, self.nlin + 12.4, cEnd[:51])
            self.string(self.nLeft + 1, self.nlin + 14.4, cEnd[51:])
            self.canvas.setFont("NimbusSanL-Regu", 8)
        else:
            self.string(self.nLeft + 1, self.nlin + 14.3, cEnd)
        self.string(
            nMr - 98, self.nlin + 14.3, tagtext(oNode=elem_dest, cTag="xBairro")
        )
        self.string(
            nMr - 52,
            self.nlin + 14.3,
            format_cep(tagtext(oNode=elem_dest, cTag="CEP")),
        )
        self.string(
            self.nLeft + 1, self.nlin + 21.1, tagtext(oNode=elem_dest, cTag="xMun")
        )
        self.string(nMr - 135, self.nlin + 21.1, tagtext(oNode=elem_dest, cTag="fone"))
        self.string(nMr - 101, self.nlin + 21.1, tagtext(oNode=elem_dest, cTag="UF"))
        self.string(nMr - 89, self.nlin + 21.1, tagtext(oNode=elem_dest, cTag="IE"))

        self.nlin += 23  # bloco ocupa até nlin+22

    def entrega_retirada(self, oXML=None, timezone=None):
        elem_entrega = findtag(oXML, "entrega")
        elem_retirada = findtag(oXML, "retirada")
        self.canvas.setFont("NimbusSanL-Bold", 7)

        if elem_entrega is not None:
            elem = elem_entrega
            self.string(self.nLeft + 1, self.nlin + 1, "INFORMAÇÕES DO LOCAL DE ENTREGA")
        elif elem_retirada is not None:
            elem = elem_retirada
            self.string(self.nLeft + 1, self.nlin + 1, "INFORMAÇÕES DO LOCAL DE RETIRADA")
        else:
            return 0

        nMr = self.width - self.nRight

        self.nlin += 1

        self.rect(self.nLeft, self.nlin + 2, self.width - self.nLeft - self.nRight, 20)
        self.hline(self.nLeft, self.nlin + 8.66, self.width - self.nLeft)
        self.hline(self.nLeft, self.nlin + 15.32, self.width - self.nLeft)
        self.vline(nMr - 25, self.nlin + 2, 6.66)
        self.vline(nMr - 70, self.nlin + 2, 6.66)
        self.vline(nMr - 25, self.nlin + 8.66, 6.66)
        self.vline(nMr - 90, self.nlin + 8.66, 6.66)
        self.vline(nMr - 25, self.nlin + 15.32, 6.66)
        self.vline(nMr - 37, self.nlin + 15.32, 6.66)
        # Labels/Fields
        self.canvas.setFont("NimbusSanL-Bold", 5)
        self.string(self.nLeft + 1, self.nlin + 3.7, "NOME/RAZÃO SOCIAL")
        self.string(nMr - 69, self.nlin + 3.7, "CNPJ/CPF")
        self.string(nMr - 24, self.nlin + 3.7, "INSCRIÇÃO ESTADUAL")
        self.string(self.nLeft + 1, self.nlin + 10.3, "ENDEREÇO")
        self.string(nMr - 89, self.nlin + 10.3, "BAIRRO/DISTRITO")
        self.string(nMr - 24, self.nlin + 10.3, "CEP")
        self.string(self.nLeft + 1, self.nlin + 17.1, "MUNICÍPIO")
        self.string(nMr - 24, self.nlin + 17.1, "FONE/FAX")
        self.string(nMr - 36, self.nlin + 17.1, "UF")
        # Conteúdo campos
        self.canvas.setFont("NimbusSanL-Regu", 8)
        self.string(
            self.nLeft + 1, self.nlin + 7.5, tagtext(oNode=elem, cTag="xNome")
        )
        cnpj_cpf = format_cnpj_cpf(
            tagtext(oNode=elem, cTag="CNPJ") or tagtext(oNode=elem, cTag="CPF")
        )
        self.string(nMr - 69, self.nlin + 7.5, cnpj_cpf)
        self.string(nMr - 24, self.nlin + 7.5, tagtext(oNode=elem, cTag="IE"))
        cEnd = (
            "%s, %s %s"
            % (
                tagtext(oNode=elem, cTag="xLgr"),
                tagtext(oNode=elem, cTag="nro"),
                tagtext(oNode=elem, cTag="xCpl"),
            )
        ).strip()
        self.string(self.nLeft + 1, self.nlin + 14.3, cEnd)
        self.string(
            nMr - 89, self.nlin + 14.3, tagtext(oNode=elem, cTag="xBairro")
        )
        self.string(nMr - 24, self.nlin + 14.3, tagtext(oNode=elem, cTag="CEP"))
        self.string(
            self.nLeft + 1, self.nlin + 21.1, tagtext(oNode=elem, cTag="xMun")
        )
        self.string(nMr - 36, self.nlin + 21.1, tagtext(oNode=elem, cTag="UF"))
        self.string(nMr - 24, self.nlin + 21.1, tagtext(oNode=elem, cTag="fone"))

        self.nlin += 23
        return 23

    # ------------------------------------------------------------------
    # Fatura / Duplicatas (facultativo - só imprime se existir cobr/dup)
    # ------------------------------------------------------------------
    def faturas(self, oXML=None, timezone=None):
        dups = oXML.findall("%sdup" % NFE)[: self.MAX_DUPLICATAS]
        if not dups:
            return

        larg = self.width - self.nLeft - self.nRight
        cw = larg / 3.0
        linhas = int(math.ceil(len(dups) / 3.0))
        altura = self.ALTURA_LINHA * linhas

        self.nlin += 1
        self.canvas.setFont("NimbusSanL-Bold", 7)
        self.string(self.nLeft + 1, self.nlin + 1, "FATURA / DUPLICATAS")
        topo = self.nlin + 2
        self.rect(self.nLeft, topo, larg, altura)
        self.vline(self.nLeft + cw, topo, altura)
        self.vline(self.nLeft + 2 * cw, topo, altura)
        for r in range(1, linhas):
            self.hline(self.nLeft, topo + self.ALTURA_LINHA * r, self.width - self.nRight)

        for i, dup in enumerate(dups):
            r, c = divmod(i, 3)
            x = self.nLeft + c * cw
            y = topo + self.ALTURA_LINHA * r
            self.canvas.setFont("NimbusSanL-Regu", 5)
            self.string(x + 1, y + 1.8, "FATURA/DUPLICATA")
            self.string(x + 22, y + 1.8, "VENCIMENTO")
            self.string(x + 43, y + 1.8, "VALOR")
            cDt, cHr = getdateByTimezone(tagtext(oNode=dup, cTag="dVenc"), timezone)
            self.canvas.setFont("NimbusSanL-Bold", 6)
            self.string(x + 1, y + 5.7, tagtext(oNode=dup, cTag="nDup"))
            self.string(x + 22, y + 5.7, cDt)
            self.stringRight(
                x + cw - 1.5,
                y + 5.7,
                format_number(tagtext(oNode=dup, cTag="vDup")),
            )

        self.nlin = topo + altura + 1

    # ------------------------------------------------------------------
    # Blocos de totais (campos em colunas iguais, rótulo + valor)
    # ------------------------------------------------------------------
    def _linha_campos(self, y, campos, ncols):
        """Desenha uma linha com ncols colunas iguais ocupando toda a largura.
        y = topo da linha. campos = [(rotulo, valor[, alinhar_esquerda])]."""
        w = (self.width - self.nLeft - self.nRight) / float(ncols)
        for i, campo in enumerate(campos):
            rotulo, valor = campo[0], campo[1]
            esquerda = len(campo) > 2 and campo[2]
            x = self.nLeft + i * w
            if i:
                self.vline(x, y, self.ALTURA_LINHA)
            self.canvas.setFont("NimbusSanL-Regu", 5)
            self.string(x + 1, y + 1.8, rotulo)
            self.canvas.setFont("NimbusSanL-Regu", 8)
            if esquerda:
                self.string(x + 1, y + 5.7, valor)
            else:
                self.stringRight(x + w - 1, y + 5.7, valor)

    def _bloco(self, titulo, linhas):
        """linhas = [(ncols, [campos])]. Desenha título, moldura e linhas."""
        larg = self.width - self.nLeft - self.nRight
        self.nlin += 1
        self.canvas.setFont("NimbusSanL-Bold", 7)
        self.string(self.nLeft + 1, self.nlin + 1, titulo)
        topo = self.nlin + 2
        altura = self.ALTURA_LINHA * len(linhas)
        self.rect(self.nLeft, topo, larg, altura)
        for i, (ncols, campos) in enumerate(linhas):
            y = topo + self.ALTURA_LINHA * i
            if i:
                self.hline(self.nLeft, y, self.width - self.nRight)
            self._linha_campos(y, campos, ncols)
        self.nlin = topo + altura + 1

    def _facultativo(self, oNode, tags):
        """True se algum dos campos facultativos existe no XML (e, conforme
        OCULTAR_FACULTATIVOS_ZERADOS, tem valor diferente de zero)."""
        for tag in tags:
            texto = tagtext(oNode=oNode, cTag=tag)
            if texto == "":
                continue
            if not self.OCULTAR_FACULTATIVOS_ZERADOS:
                return True
            try:
                if float(texto) != 0:
                    return True
            except ValueError:
                return True
        return False

    def totais_produtos_nota(self, oXML=None):
        t = findtag(oXML, "total")

        def fn(tag):
            return format_number(tagtext(oNode=t, cTag=tag))

        self._bloco(
            "TOTAL DOS PRODUTOS E TOTAL DA NOTA",
            [
                (
                    5,
                    [
                        ("VALOR TOTAL DOS PRODUTOS", fn("vProd")),
                        ("VALOR DO FRETE", fn("vFrete")),
                        ("VALOR DO SEGURO", fn("vSeg")),
                        ("DESCONTO", fn("vDesc")),
                        ("OUTRAS DESPESAS ACESSÓRIAS", fn("vOutro")),
                    ],
                ),
                (5, [("VALOR TOTAL DA NOTA", fn("vNF"))]),
            ],
        )

    def totais_icms_ipi(self, oXML=None):
        t = findtag(oXML, "total")

        def fn(tag):
            return format_number(tagtext(oNode=t, cTag=tag))

        def fq(tag):  # bases quantitativas (monofasia): até 4 casas
            return format_number_flex(tagtext(oNode=t, cTag=tag), 2, 4)

        linhas = [
            (
                5,
                [
                    ("BASE DE CÁLCULO DO ICMS", fn("vBC")),
                    ("VALOR DO ICMS", fn("vICMS")),
                    ("BASE DE CÁLCULO DO ICMS ST", fn("vBCST")),
                    ("VALOR DO ICMS ST", fn("vST")),
                    ("VALOR DO IPI", fn("vIPI")),
                ],
            )
        ]
        if self._facultativo(t, ("vFCP", "vFCPST", "vICMSUFDest", "vFCPUFDest")):
            linhas.append(
                (
                    4,
                    [
                        ("VALOR DO FCP", fn("vFCP")),
                        ("VALOR DO FCP RETIDO POR ST", fn("vFCPST")),
                        ("VALOR DO DIFAL NA UF DE DESTINO", fn("vICMSUFDest")),
                        ("VALOR DO FCP NA UF DE DESTINO", fn("vFCPUFDest")),
                    ],
                )
            )
        if self._facultativo(
            t, ("qBCMono", "vICMSMono", "qBCMonoReten", "vICMSMonoReten")
        ):
            linhas.append(
                (
                    4,
                    [
                        ("BC DO ICMS MONOFÁSICO", fq("qBCMono")),
                        ("VALOR DO ICMS MONOFÁSICO", fn("vICMSMono")),
                        ("BC DO ICMS MONOFÁSICO POR RETENÇÃO", fq("qBCMonoReten")),
                        ("VALOR DO ICMS MONOFÁSICO POR RETENÇÃO", fn("vICMSMonoReten")),
                    ],
                )
            )
        self._bloco("TOTAL DO ICMS / IPI", linhas)

    def totais_ibs_cbs_is(self, oXML=None):
        """NT 2026.010 item 4.1 - novo bloco 'Total do IBS/CBS/IS'."""
        t = findtag(oXML, "total")

        def fn(tag):
            return format_number(tagtext(oNode=t, cTag=tag))

        linhas = [
            (
                4,
                [
                    ("VALOR DA CBS", fn("vCBS")),
                    ("VALOR DO IBS UF", fn("vIBSUF")),
                    ("VALOR DO IBS MUNICÍPIO", fn("vIBSMun")),
                    ("VALOR DO IMPOSTO SELETIVO", fn("vIS")),
                ],
            )
        ]
        if self._facultativo(
            t, ("vIBSMono", "vCBSMono", "vIBSMonoReten", "vCBSMonoReten")
        ):
            linhas.append(
                (
                    4,
                    [
                        ("VALOR DO IBS MONOFÁSICO", fn("vIBSMono")),
                        ("VALOR DA CBS MONOFÁSICA", fn("vCBSMono")),
                        ("VALOR DO IBS MONOFÁSICO POR RETENÇÃO", fn("vIBSMonoReten")),
                        ("VALOR DA CBS MONOFÁSICA POR RETENÇÃO", fn("vCBSMonoReten")),
                    ],
                )
            )
        self._bloco("TOTAL DO IBS / CBS / IS", linhas)

    def calculo_issqn(self, oXML=None):
        elem_emit = findtag(oXML, "emit")
        issqn = findtag(findtag(oXML, "total"), "ISSQNtot")
        if issqn is None:
            return

        def fn(tag):
            return format_number(tagtext(oNode=issqn, cTag=tag))

        self._bloco(
            "CÁLCULO DO ISSQN",
            [
                (
                    4,
                    [
                        (
                            "INSCRIÇÃO MUNICIPAL",
                            tagtext(oNode=elem_emit, cTag="IM"),
                            True,
                        ),
                        ("VALOR TOTAL DOS SERVIÇOS", fn("vServ")),
                        ("BASE DE CÁLCULO DO ISSQN", fn("vBC")),
                        ("VALOR DO ISSQN", fn("vISS")),
                    ],
                )
            ],
        )

    # ------------------------------------------------------------------
    # Transportador / Volumes (só imprime se houver dados de transporte)
    # ------------------------------------------------------------------
    def transportes(self, oXML=None):
        el_transp = findtag(oXML, "transp")
        veic_transp = findtag(oXML, "veicTransp")
        if el_transp is None:
            return
        if tagtext(oNode=el_transp, cTag="modFrete") in ("", "9") and not any(
            hastag(el_transp, tag) for tag in ("transporta", "veicTransp", "vol")
        ):
            return
        nMr = self.width - self.nRight

        self.nlin += 1
        self.canvas.setFont("NimbusSanL-Bold", 7)
        self.string(
            self.nLeft + 1, self.nlin + 1, "TRANSPORTADOR / VOLUMES TRANSPORTADOS"
        )
        self.canvas.setFont("NimbusSanL-Regu", 5)
        self.rect(self.nLeft, self.nlin + 2, self.width - self.nLeft - self.nRight, 20)
        self.hline(self.nLeft, self.nlin + 8.6, self.width - self.nLeft)
        self.hline(self.nLeft, self.nlin + 15.2, self.width - self.nLeft)
        self.vline(nMr - 26, self.nlin + 2, 13.2)
        self.vline(nMr - 33, self.nlin + 2, 13.2)
        self.vline(nMr - 67, self.nlin + 2, 6.6)
        self.vline(nMr - 123, self.nlin + 2, 6.6)
        self.vline(nMr - 53, self.nlin + 2, 6.6)
        self.vline(nMr - 26, self.nlin + 15.2, 6.6)
        self.vline(nMr - 49, self.nlin + 15.2, 6.6)
        self.vline(nMr - 102, self.nlin + 8.6, 6.6)
        self.vline(nMr - 85, self.nlin + 15.2, 6.6)
        self.vline(nMr - 121, self.nlin + 15.2, 6.6)
        self.vline(nMr - 160, self.nlin + 15.2, 6.6)
        # Labels/Fields
        self.string(nMr - 25, self.nlin + 3.8, "CNPJ / CPF")
        self.string(nMr - 52, self.nlin + 3.8, "PLACA DO VEÍCULO")
        self.string(nMr - 66, self.nlin + 3.8, "CÓDIGO ANTT")
        self.string(nMr - 122, self.nlin + 3.8, "FRETE POR CONTA")
        self.string(self.nLeft + 1, self.nlin + 3.8, "RAZÃO SOCIAL")
        self.string(nMr - 32, self.nlin + 3.8, "UF")
        self.string(nMr - 25, self.nlin + 10.3, "INSCRIÇÃO ESTADUAL")
        self.string(nMr - 32, self.nlin + 10.3, "UF")
        self.string(nMr - 101, self.nlin + 10.3, "MUNICÍPIO")
        self.string(self.nLeft + 1, self.nlin + 10.3, "ENDEREÇO")
        self.string(nMr - 48, self.nlin + 17, "PESO BRUTO")
        self.string(nMr - 25, self.nlin + 17, "PESO LÍQUIDO")
        self.string(nMr - 84, self.nlin + 17, "NUMERAÇÃO")
        self.string(nMr - 120, self.nlin + 17, "MARCA")
        self.string(nMr - 159, self.nlin + 17, "ESPÉCIE")
        self.string(self.nLeft + 1, self.nlin + 17, "QUANTIDADE")
        # Conteúdo campos
        self.canvas.setFont("NimbusSanL-Regu", 7)
        self.string(
            self.nLeft + 1, self.nlin + 7.7, tagtext(oNode=el_transp, cTag="xNome")[:42]
        )
        self.string(
            self.nLeft + 68,
            self.nlin + 7.7,
            self.oFrete.get(tagtext(oNode=el_transp, cTag="modFrete"), ""),
        )
        self.string(
            self.nLeft + 122, self.nlin + 7.7, tagtext(oNode=el_transp, cTag="RNTC")
        )
        self.string(
            self.nLeft + 136, self.nlin + 7.7, tagtext(oNode=el_transp, cTag="placa")
        )
        self.string(
            self.nLeft + 157, self.nlin + 7.7, tagtext(oNode=veic_transp, cTag="UF")
        )
        self.string(
            nMr - 25,
            self.nlin + 7.7,
            format_cnpj_cpf(
                tagtext(oNode=el_transp, cTag="CNPJ")
                or tagtext(oNode=el_transp, cTag="CPF")
            ),
        )
        self.canvas.setFont("NimbusSanL-Regu", 8)
        self.string(
            self.nLeft + 1,
            self.nlin + 14.2,
            tagtext(oNode=el_transp, cTag="xEnder")[:45],
        )
        self.string(
            self.nLeft + 89, self.nlin + 14.2, tagtext(oNode=el_transp, cTag="xMun")
        )
        self.string(nMr - 32, self.nlin + 14.2, tagtext(oNode=el_transp, cTag="UF"))
        self.string(nMr - 25, self.nlin + 14.2, tagtext(oNode=el_transp, cTag="IE"))
        self.string(
            self.nLeft + 1, self.nlin + 21.2, tagtext(oNode=el_transp, cTag="qVol")
        )
        self.string(
            self.nLeft + 31, self.nlin + 21.2, tagtext(oNode=el_transp, cTag="esp")
        )
        self.string(
            self.nLeft + 70, self.nlin + 21.2, tagtext(oNode=el_transp, cTag="marca")
        )
        self.string(
            self.nLeft + 106, self.nlin + 21.2, tagtext(oNode=el_transp, cTag="nVol")
        )
        self.stringRight(
            nMr - 27,
            self.nlin + 21.2,
            format_number(tagtext(oNode=el_transp, cTag="pesoB"), 3),
        )
        self.stringRight(
            nMr - 1,
            self.nlin + 21.2,
            format_number(tagtext(oNode=el_transp, cTag="pesoL"), 3),
        )

        self.nlin += 23

    # ------------------------------------------------------------------
    # Dados dos Produtos / Serviços (NT 2026.010 item 4.3)
    # ------------------------------------------------------------------
    @staticmethod
    def _aliquota_rt(grupo, tag_aliquota):
        """Regra de impressão das alíquotas IBS UF / IBS Mun / CBS: se o grupo
        gRed for informado, exibe a alíquota efetiva (pAliqEfet); senão exibe
        a alíquota vigente (pIBSUF, pIBSMun ou pCBS)."""
        if grupo is None:
            return ""
        gred = findtag(grupo, "gRed")
        if gred is not None:
            efetiva = tagtext(oNode=gred, cTag="pAliqEfet")
            if efetiva:
                return efetiva
        return tagtext(oNode=grupo, cTag=tag_aliquota)

    def _preparar_itens(self, oXML):
        """Extrai do XML, uma única vez, tudo o que será impresso em cada item
        (inclusive a altura da linha, usada na paginação)."""
        itens = []
        larg_desc = self.COLS_ITEM[0] - 1.6

        for det in oXML.findall(".//%sdet" % NFE):
            prod = findtag(det, "prod")
            imposto = findtag(det, "imposto")
            icms = findtag(imposto, "ICMS")
            ipi = findtag(imposto, "IPI")
            imp_sel = findtag(imposto, "IS")
            ibscbs = findtag(imposto, "IBSCBS")
            g_ibsuf = findtag(ibscbs, "gIBSUF")
            g_ibsmun = findtag(ibscbs, "gIBSMun")
            g_cbs = findtag(ibscbs, "gCBS")

            def val(grupo, tag, padrao=""):
                # ICMS/IPI mantêm o "0,00" de sempre quando o grupo existe;
                # os campos da Reforma Tributária ficam em branco se ausentes.
                texto = tagtext(oNode=grupo, cTag=tag)
                if texto == "" and grupo is not None:
                    return padrao
                return texto

            # Descrição
            xprod = tagtext(oNode=prod, cTag="xProd")
            if self.exibir_cod_produto:
                xprod = "%s - %s" % (tagtext(oNode=prod, cTag="cProd"), xprod)
            desc = wrap_width(xprod, "NimbusSanL-Regu", 5, larg_desc)
            inf_ad = findtag(det, "infAdProd")
            if inf_ad is not None and inf_ad.text:
                desc += wrap_width(inf_ad.text, "NimbusSanL-Regu", 5, larg_desc)

            # [NCM ...] [cClassTrib ...] (última linha da descrição)
            partes = []
            if tagtext(oNode=prod, cTag="NCM"):
                partes.append("[NCM %s]" % tagtext(oNode=prod, cTag="NCM"))
            if tagtext(oNode=ibscbs, cTag="cClassTrib"):
                partes.append("[cClassTrib %s]" % tagtext(oNode=ibscbs, cTag="cClassTrib"))
            tags = " ".join(partes)

            nlinhas = max(len(desc) + (1 if tags else 0), 4)

            cst = tagtext(oNode=icms, cTag="orig") + (
                tagtext(oNode=icms, cTag="CST") or tagtext(oNode=icms, cTag="CSOSN")
            )

            itens.append(
                {
                    "desc": desc,
                    "tags": tags,
                    "nlinhas": nlinhas,
                    "altura": nlinhas * self.STEP_ITEM,
                    "cst": cst,
                    "cfop": tagtext(oNode=prod, cTag="CFOP"),
                    "qtd": format_number_flex(tagtext(oNode=prod, cTag="qCom")),
                    "un": tagtext(oNode=prod, cTag="uCom"),
                    "vun": format_number_flex(tagtext(oNode=prod, cTag="vUnCom")),
                    "vprod": format_number(tagtext(oNode=prod, cTag="vProd")),
                    "bases": [
                        ("ICMS", format_number(val(icms, "vBC", "0.00"))),
                        ("IBS / CBS", format_number(tagtext(oNode=ibscbs, cTag="vBC"))),
                        ("IS", format_number(tagtext(oNode=imp_sel, cTag="vBCIS"))),
                        ("IPI", format_number(val(ipi, "vBC", "0.00"))),
                    ],
                    "aliq": [
                        (
                            ("ICMS", format_percent(val(icms, "pICMS", "0.00"))),
                            ("CBS", format_percent(self._aliquota_rt(g_cbs, "pCBS"))),
                        ),
                        (
                            (
                                "IBS UF",
                                format_percent(self._aliquota_rt(g_ibsuf, "pIBSUF")),
                            ),
                            ("IPI", format_percent(val(ipi, "pIPI", "0.00"))),
                        ),
                        (
                            (
                                "IBS MUN",
                                format_percent(self._aliquota_rt(g_ibsmun, "pIBSMun")),
                            ),
                            ("IS", format_percent(tagtext(oNode=imp_sel, cTag="pIS"))),
                        ),
                    ],
                    "trib": [
                        (
                            ("ICMS", format_number(val(icms, "vICMS", "0.00"))),
                            ("CBS", format_number(tagtext(oNode=g_cbs, cTag="vCBS"))),
                        ),
                        (
                            (
                                "IBS UF",
                                format_number(tagtext(oNode=g_ibsuf, cTag="vIBSUF")),
                            ),
                            ("IPI", format_number(val(ipi, "vIPI", "0.00"))),
                        ),
                        (
                            (
                                "IBS MUN",
                                format_number(tagtext(oNode=g_ibsmun, cTag="vIBSMun")),
                            ),
                            ("IS", format_number(tagtext(oNode=imp_sel, cTag="vIS"))),
                        ),
                    ],
                }
            )
        return itens

    def produtos(self, itens=None, index=0, max_y=None, forcar=False):
        """Desenha a tabela de produtos a partir de itens[index] até max_y (mm)
        e retorna o índice do próximo item ainda não impresso.
        forcar=True garante que ao menos um item seja impresso (evita laço
        infinito de folhas quando um item é maior que o espaço disponível)."""
        nMr = self.width - self.nRight
        nStep = self.STEP_ITEM

        self.nlin += 1
        topo = self.nlin + 2
        nH = max_y - topo
        if not forcar and nH < 25:
            # sem espaço útil nesta folha: a tabela começa na próxima
            return index

        self.canvas.setFont("NimbusSanL-Bold", 7)
        self.string(self.nLeft + 1, self.nlin + 1, "DADOS DOS PRODUTOS / SERVIÇOS")
        self.rect(self.nLeft, topo, nMr - self.nLeft, nH)
        self.hline(self.nLeft, self.nlin + 8, nMr)

        # Colunas: xs[i]..xs[i+1]
        xs = [self.nLeft]
        for w in self.COLS_ITEM:
            xs.append(xs[-1] + w)
        for x in xs[1:-1]:
            self.vline(x, topo, nH)

        self.canvas.setFont("NimbusSanL-Bold", 5.5)
        centro = [(xs[i] + xs[i + 1]) / 2.0 for i in range(len(xs) - 1)]
        self.stringcenter(centro[0], self.nlin + 5.5, "DESCRIÇÃO DO PRODUTO / SERVIÇO")
        self.stringcenter(centro[1], self.nlin + 4.5, "CST /")
        self.stringcenter(centro[1], self.nlin + 6.5, "CFOP")
        self.stringcenter(centro[2], self.nlin + 5.5, "QTD / UN")
        self.stringcenter(centro[3], self.nlin + 5.5, "VLR UNIT")
        self.stringcenter(centro[4], self.nlin + 5.5, "VLR TOTAL")
        self.stringcenter(centro[5], self.nlin + 5.5, "BASES DE CÁLCULO")
        self.stringcenter(centro[6], self.nlin + 5.5, "ALÍQUOTAS")
        self.stringcenter(centro[7], self.nlin + 5.5, "VALOR DOS TRIBUTOS")

        y_ini = self.nlin + 8 + self.TOPO_ITEM + 0.3
        y = y_ini
        while index < len(itens):
            it = itens[index]
            altura = it["altura"]
            maxlin = it["nlinhas"]
            if (y - self.TOPO_ITEM) + altura > max_y:
                if forcar and y == y_ini:
                    # item maior que a folha: imprime só o que couber
                    maxlin = max(int((max_y - (y - self.TOPO_ITEM)) / nStep), 1)
                    altura = maxlin * nStep
                else:
                    break
            self._desenhar_item(it, xs, y, maxlin)

            self.canvas.setStrokeColor(gray)
            self.hline(self.nLeft, min(y - self.TOPO_ITEM + altura, max_y), nMr)
            self.canvas.setStrokeColor(black)

            y += altura
            index += 1

        self.nlin = max_y
        return index

    def _desenhar_item(self, it, xs, y, maxlin):
        nStep = self.STEP_ITEM

        # Descrição + [NCM] [cClassTrib] (esta última sempre na base da linha)
        self.canvas.setFont("NimbusSanL-Regu", 5)
        for k, linha in enumerate(it["desc"][:maxlin]):
            self.string(xs[0] + 0.8, y + k * nStep, linha)
        if it["tags"]:
            self.string(xs[0] + 0.8, y + (min(it["nlinhas"], maxlin) - 1) * nStep, it["tags"])

        # CST / CFOP
        self.string(xs[1] + 0.8, y, "CST")
        self.stringRight(xs[2] - 0.8, y, it["cst"])
        self.string(xs[1] + 0.8, y + nStep, "CFOP")
        self.stringRight(xs[2] - 0.8, y + nStep, it["cfop"])

        # QTD / UN, VLR UNIT, VLR TOTAL
        self.stringRight(xs[3] - 0.8, y, it["qtd"])
        self.stringRight(xs[3] - 0.8, y + nStep, it["un"])
        self.stringRight(xs[4] - 0.8, y, it["vun"])
        self.stringRight(xs[5] - 0.8, y, it["vprod"])

        # Bases de cálculo: ICMS / IBS-CBS / IS / IPI
        self.canvas.setFont("NimbusSanL-Regu", 4.5)
        for r, (rotulo, valor) in enumerate(it["bases"]):
            self.string(xs[5] + 0.8, y + r * nStep, rotulo)
            self.stringRight(xs[6] - 0.8, y + r * nStep, valor)

        # Alíquotas e Valores dos tributos (duas colunas por linha)
        self._grade_pares(xs[6], xs[7], y, it["aliq"])
        self._grade_pares(xs[7], xs[8], y, it["trib"])

    def _grade_pares(self, x0, x1, y, pares):
        meio = (x0 + x1) / 2.0
        self.canvas.setFont("NimbusSanL-Regu", 4.5)
        for r, (esq, dir_) in enumerate(pares):
            yy = y + r * self.STEP_ITEM
            self.string(x0 + 0.8, yy, esq[0])
            self.stringRight(meio - 0.6, yy, esq[1])
            self.string(meio + 0.8, yy, dir_[0])
            self.stringRight(x1 - 0.8, yy, dir_[1])

    # ------------------------------------------------------------------
    # Dados adicionais + QR Code
    # ------------------------------------------------------------------
    def adicionais(self, oXML=None, y=0):
        el_infAdic = findtag(oXML, "infAdic")
        qr = tagtext(oNode=oXML, cTag="qrCode").strip()

        larg_total = self.width - self.nLeft - self.nRight
        larg_qr = 38
        gap = 2
        larg = larg_total - (larg_qr + gap) if qr else larg_total
        topo = y + 2
        alt = self.ADIC_ALTURA - 2

        self.canvas.setFont("NimbusSanL-Bold", 6)
        self.string(self.nLeft + 1, y + 1, "DADOS ADICIONAIS")
        self.rect(self.nLeft, topo, larg, alt)
        x_fisco = self.nLeft + larg * 0.64
        self.vline(x_fisco, topo, alt)
        self.canvas.setFont("NimbusSanL-Regu", 5)
        self.string(self.nLeft + 1, topo + 2, "INFORMAÇÕES COMPLEMENTARES")
        self.string(x_fisco + 1, topo + 2, "RESERVADO AO FISCO")

        # Informações complementares
        style = ParagraphStyle(
            "adic", fontName="NimbusSanL-Regu", fontSize=6, leading=7
        )
        fisco = tagtext(oNode=el_infAdic, cTag="infAdFisco")
        observacoes = tagtext(oNode=el_infAdic, cTag="infCpl")
        if fisco:
            observacoes = fisco + " " + observacoes
        P = Paragraph(texto_para_paragraph(observacoes), style)
        larg_p = (x_fisco - self.nLeft - 2) * mm
        alt_p = (alt - 4) * mm
        w, h = P.wrap(larg_p, alt_p)
        if h > alt_p:
            partes = P.split(larg_p, alt_p)
            if partes:
                P = partes[0]
                w, h = P.wrap(larg_p, alt_p)
        P.drawOn(
            self.canvas,
            (self.nLeft + 1) * mm,
            (self.height - topo - 2.8) * mm - h,
        )

        # QR Code (NT 2026.010 item 4.5): só se existir qrCode (ZX02) no XML
        if qr:
            x_qr = self.nLeft + larg + gap
            self.rect(x_qr, topo, larg_qr, alt)
            self.canvas.setFont("NimbusSanL-Bold", 6)
            self.stringcenter(x_qr + larg_qr / 2.0, topo + 3.5, "QR CODE")
            self.draw_qrcode(x_qr + (larg_qr - 30) / 2.0, topo + 6, 30, qr)

    def draw_qrcode(self, x, y, size, value):
        """Desenha o QR Code (x, y = canto superior esquerdo; size em mm)."""
        widget = QrCodeWidget(value, barLevel="M")
        b = widget.getBounds()
        w = b[2] - b[0]
        h = b[3] - b[1]
        lado = size * mm
        d = Drawing(lado, lado, transform=[lado / w, 0, 0, lado / h, 0, 0])
        d.add(widget)
        renderPDF.draw(d, self.canvas, x * mm, (self.height - y - size) * mm)

    # ------------------------------------------------------------------
    # Canhoto (facultativo)
    # ------------------------------------------------------------------
    def recibo_entrega(self, oXML=None, timezone=None):
        el_ide = findtag(oXML, "ide")
        el_emit = findtag(oXML, "emit")

        nW = 40
        nH = 17
        self.canvas.setLineWidth(0.5)
        self.rect(self.nLeft, self.nlin, self.width - (self.nLeft + self.nRight), nH)
        self.hline(self.nLeft, self.nlin + 8.5, self.width - self.nRight - nW)
        self.vline(self.width - self.nRight - nW, self.nlin, nH)
        self.vline(self.nLeft + nW, self.nlin + 8.5, 8.5)

        # Labels
        self.canvas.setFont("NimbusSanL-Regu", 5)
        self.string(self.nLeft + 1, self.nlin + 10.2, "DATA DE RECEBIMENTO")
        self.string(
            self.nLeft + 41, self.nlin + 10.2, "IDENTIFICAÇÃO E ASSINATURA DO RECEBEDOR"
        )
        self.canvas.setFont("NimbusSanL-Bold", 8)
        self.stringcenter(self.width - self.nRight - (nW / 2), self.nlin + 4, "NF-e")
        # Conteúdo campos
        self.canvas.setFont("NimbusSanL-Bold", 8)
        cNF = tagtext(oNode=el_ide, cTag="nNF")
        cNF = "{0:011,}".format(int(cNF)).replace(",", ".")
        self.string(self.width - self.nRight - nW + 2, self.nlin + 9, "Nº %s" % (cNF))
        self.string(
            self.width - self.nRight - nW + 2,
            self.nlin + 14,
            "SÉRIE %s" % (tagtext(oNode=el_ide, cTag="serie")),
        )

        cString = (
            "RECEBEMOS DE %s OS PRODUTOS/SERVIÇOS CONSTANTES DA NOTA FISCAL "
            "ELETRÔNICA INDICADA AO LADO"
        ) % escape(tagtext(oNode=el_emit, cTag="xNome"))

        style = ParagraphStyle(
            "recibo", fontName="NimbusSanL-Regu", fontSize=6, leading=7
        )
        P = Paragraph(cString, style)
        w, h = P.wrap(149 * mm, 7 * mm)
        P.drawOn(
            self.canvas,
            (self.nLeft + 1) * mm,
            ((self.height - self.nlin - 1.2) * mm) - h,
        )

        self.nlin += 20
        self.hline(self.nLeft, self.nlin, self.width - self.nRight)
        self.nlin += 2

    # ------------------------------------------------------------------
    # Primitivas
    # ------------------------------------------------------------------
    def newpage(self):
        self.nlin = self.nTop
        self.Page += 1
        self.canvas.showPage()

    def hline(self, x, y, width):
        y = self.height - y
        self.canvas.line(x * mm, y * mm, width * mm, y * mm)

    def vline(self, x, y, width):
        width = self.height - y - width
        y = self.height - y
        self.canvas.line(x * mm, y * mm, x * mm, width * mm)

    def rect(self, col, lin, nWidth, nHeight, fill=False):
        lin = self.height - nHeight - lin
        self.canvas.rect(
            col * mm, lin * mm, nWidth * mm, nHeight * mm, stroke=True, fill=fill
        )

    def string(self, x, y, value):
        y = self.height - y
        self.canvas.drawString(x * mm, y * mm, value)

    def stringRight(self, x, y, value):
        y = self.height - y
        self.canvas.drawRightString(x * mm, y * mm, value)

    def stringcenter(self, x, y, value):
        y = self.height - y
        self.canvas.drawCentredString(x * mm, y * mm, value)

    def writeto_pdf(self, fileObj):
        pdf_out = self.oPDF_IO.getvalue()
        self.oPDF_IO.close()
        fileObj.write(pdf_out)

    def _generate_cce(self, cce_xml=None, oXML=None, timezone=None):
        self.canvas.setLineWidth(0.2)

        # labels
        self.canvas.setFont("NimbusSanL-Bold", 12)
        self.stringcenter(105, 10, u"Carta de Correção")
        self.canvas.setFont("NimbusSanL-Regu", 6)
        self.string(10, 18, u"RAZÃO SOCIAL DO EMITENTE")
        self.string(10, 24, u"CNPJ DO EMITENTE")
        self.string(10, 30, u"CHAVE DE ACESSO DA NF-E")
        self.string(10, 36, u"DATA DA CORREÇÃO")
        self.string(10, 42, u"ID")
        self.stringcenter(105, 48, u"CORREÇÃO")

        # lines
        self.hline(9, 14, 200)
        self.hline(9, 20, 200)
        self.hline(9, 26, 200)
        self.hline(9, 32, 200)
        self.hline(9, 38, 200)
        self.hline(9, 44, 200)
        self.hline(9, 50, 200)

        # values
        infNFe = oXML.find(".//{http://www.portalfiscal.inf.br/nfe}infNFe")
        res_partner = infNFe.find(".//{http://www.portalfiscal.inf.br/nfe}xNome")

        elem_infNFe = cce_xml.find(".//{http://www.portalfiscal.inf.br/nfe}infEvento")

        res_partner = tagtext(oNode=infNFe, cTag="xNome")
        self.string(82, 18, res_partner)
        cnpj = format_cnpj_cpf(tagtext(oNode=elem_infNFe, cTag="CNPJ"))
        self.string(82, 24, cnpj)
        chave_acesso = tagtext(oNode=elem_infNFe, cTag="chNFe")
        self.string(82, 30, chave_acesso)
        data_correcao = getdateByTimezone(
            tagtext(oNode=elem_infNFe, cTag="dhEvento"), timezone
        )
        data_correcao = data_correcao[0] + "  " + data_correcao[1]
        self.string(82, 36, data_correcao)
        cce_id = elem_infNFe.values()[0]
        self.string(82, 42, cce_id)

        correcao = tagtext(oNode=elem_infNFe, cTag="xCorrecao")

        w, h, paragraph = self._paragraph(
            correcao, "NimbusSanL-Regu", 10, 190 * mm, 20 * mm
        )
        paragraph.drawOn(self.canvas, 10 * mm, (297 - 52) * mm - h)

        self.hline(9, 54 + (h / mm), 200)
        self.stringcenter(105, 58 + (h / mm), u"CONDIÇÃO DE USO")
        self.hline(9, 60 + (h / mm), 200)

        condicoes = tagtext(oNode=elem_infNFe, cTag="xCondUso")

        w2, h2, paragraph = self._paragraph(
            condicoes, "NimbusSanL-Regu", 10, 190 * mm, 20 * mm
        )
        paragraph.drawOn(self.canvas, 10 * mm, (297 - 62) * mm - h - h2)

        self.hline(9, 68 + ((h + h2) / mm), 200)

        self.vline(80, 14, 30)
        self.vline(9, 14, 54 + ((h + h2) / mm))
        self.vline(200, 14, 54 + ((h + h2) / mm))

    def _paragraph(self, text, font, font_size, x, y):
        ptext = "<font size=%s>%s</font>" % (font_size, text)
        style = ParagraphStyle(name="Normal", fontName=font, fontSize=font_size,)
        paragraph = Paragraph(ptext, style=style)
        w, h = paragraph.wrapOn(self.canvas, x, y)
        return w, h, paragraph