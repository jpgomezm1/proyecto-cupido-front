#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
API REST para Shared Property Selections
Permite guardar y recuperar selecciones de propiedades compartidas
"""

from flask import Blueprint, jsonify, request, send_file
from src.db.database import DatabaseManager
from src.api.pdf_generator import PropertyPDFGenerator
import traceback
import uuid
from datetime import datetime

# Crear blueprint
shared_selections_bp = Blueprint('shared_selections', __name__, url_prefix='/api/shared-selections')


def get_db():
    """Helper para obtener conexión a la base de datos"""
    db = DatabaseManager()
    if not db.connect():
        raise ConnectionError("No se pudo conectar a la base de datos")
    return db


@shared_selections_bp.route('', methods=['POST'])
def create_selection():
    """
    POST /api/shared-selections

    Crea una nueva selección de propiedades para compartir

    Body:
    {
        "conversation_id": 123,  // opcional
        "property_ids": [1, 2, 3],
        "user_id": 5  // opcional - ID del chat_user que crea el share
    }

    Returns:
    {
        "success": true,
        "data": {
            "id": 1,
            "share_id": "abc123..."
        }
    }
    """
    db = None
    try:
        db = get_db()
        data = request.get_json()

        if not data:
            return jsonify({'success': False, 'error': 'No data provided'}), 400

        # Quien firma la selección sale de la sesión, nunca del body: si no,
        # cualquiera publicaba "propuestas" a nombre de otro agente y veía su teléfono.
        from src.api.access import es_admin, usuario_chat
        usuario = usuario_chat()
        if usuario:
            user_id = usuario['id']
        elif es_admin():
            user_id = data.get('user_id')
        else:
            return jsonify({'success': False, 'error': 'Inicia sesión para compartir'}), 401

        property_ids = [int(i) for i in (data.get('property_ids') or [])
                        if str(i).strip().isdigit()][:30]
        conversation_id = data.get('conversation_id')

        if not property_ids or len(property_ids) == 0:
            return jsonify({'success': False, 'error': 'Se requiere al menos una propiedad'}), 400

        # Generar ID único para compartir
        share_id = str(uuid.uuid4())[:12]

        # Verificar que existe la tabla, si no, crearla
        db.cursor.execute("""
            CREATE TABLE IF NOT EXISTS shared_property_selections (
                id SERIAL PRIMARY KEY,
                share_id VARCHAR(50) UNIQUE NOT NULL,
                conversation_id INTEGER,
                property_ids INTEGER[] NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                expires_at TIMESTAMP DEFAULT (CURRENT_TIMESTAMP + INTERVAL '30 days'),
                view_count INTEGER DEFAULT 0,
                user_id INTEGER REFERENCES chat_users(id) ON DELETE SET NULL
            )
        """)
        db.conn.commit()

        # Insertar la selección con user_id
        db.cursor.execute("""
            INSERT INTO shared_property_selections (share_id, conversation_id, property_ids, user_id)
            VALUES (%s, %s, %s, %s)
            RETURNING id, share_id
        """, (share_id, conversation_id, property_ids, user_id))

        result = db.cursor.fetchone()
        db.conn.commit()

        return jsonify({
            'success': True,
            'data': {
                'id': result['id'],
                'share_id': result['share_id']
            }
        }), 201

    except Exception as e:
        print(f"❌ Error en create_selection: {e}")
        traceback.print_exc()
        if db:
            db.conn.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if db:
            db.disconnect()


def _registrar_vista_lista(selection, share_id: str, lista, n: int) -> None:
    """Best-effort: nunca rompe la página del cliente."""
    try:
        dueno = selection.get('user_id')
        if not dueno:
            return
        from src.api.chat_auth import get_current_user
        quien = get_current_user()
        if quien and int(quien.get('id') or 0) == int(dueno):
            return
        cliente = (lista or {}).get('cliente')
        titulo = (f"la lista para {cliente}" if cliente else
                  f"la lista de {n} {'inmueble' if n == 1 else 'inmuebles'}" if n else "tu lista de inmuebles")
        from src.services import marca_service
        marca_service.registrar_vista(dueno, 'lista', f"lista:{share_id}", titulo)
    except Exception as e:  # noqa: BLE001
        print(f"[SHARED] vista de lista: {e}")


@shared_selections_bp.route('/<share_id>', methods=['GET'])
def get_selection(share_id: str):
    """
    GET /api/shared-selections/:share_id

    Obtiene una selección de propiedades por su share_id

    Returns:
    {
        "success": true,
        "data": {
            "id": 1,
            "share_id": "abc123...",
            "properties": [...],
            "agent": {
                "name": "Nombre Agente",
                "phone": "+573001234567",
                "whatsapp": "573001234567"
            }
        }
    }
    """
    db = None
    try:
        db = get_db()

        # Obtener la selección con JOIN a chat_users para obtener teléfono del agente
        db.cursor.execute("""
            SELECT
                s.id,
                s.share_id,
                s.conversation_id,
                s.property_ids,
                s.created_at,
                s.user_id,
                cu.nombre as agent_name,
                CASE WHEN cu.telefono_verificado THEN cu.telefono END as agent_phone
            FROM shared_property_selections s
            LEFT JOIN chat_users cu ON s.user_id = cu.id
            WHERE s.share_id = %s
            AND (s.expires_at IS NULL OR s.expires_at > CURRENT_TIMESTAMP)
        """, (share_id,))

        selection = db.cursor.fetchone()

        if not selection:
            return jsonify({'success': False, 'error': 'Selección no encontrada o expirada'}), 404

        # Incrementar contador de vistas
        db.cursor.execute("""
            UPDATE shared_property_selections
            SET view_count = view_count + 1
            WHERE id = %s
        """, (selection['id'],))
        db.conn.commit()

        # Obtener las propiedades. El link de la lista de un cliente (clientes_service.link_lista)
        # se lee en vivo: si el agente quita, agrega u ordena, el cliente ve la lista al día.
        from src.services.clientes_service import info_lista, lista_de_share
        en_vivo = lista_de_share(db.cursor, share_id)
        property_ids = en_vivo if en_vivo is not None else selection['property_ids']
        # Lista de un cliente: su primer nombre y lo que ya marcó («Me interesa» / «No es para mí»).
        lista = info_lista(db.cursor, share_id) if en_vivo is not None else None

        # Quién vio tu link (15-nov-2026): las listas que el agente comparte desde Findy o desde la ficha
        # de su cliente también cuentan y le avisan (antes solo fichas, comparativas e informes). Si quien
        # abre es el mismo agente (revisando su link), no cuenta.
        _registrar_vista_lista(selection, share_id, lista, len(property_ids or []))

        # Construir info del agente si existe
        agent_info = None
        if selection.get('user_id') and selection.get('agent_phone'):
            agent_phone = selection['agent_phone']
            agent_info = {
                'id': selection['user_id'],
                'name': selection['agent_name'] or 'Fynder',
                'phone': agent_phone,
                'whatsapp': agent_phone.replace('+', '') if agent_phone else None
            }

        if not property_ids:
            return jsonify({
                'success': True,
                'data': {
                    'id': selection['id'],
                    'share_id': selection['share_id'],
                    'properties': [],
                    'created_at': selection['created_at'].isoformat() if selection['created_at'] else None,
                    'agent': agent_info,
                    'lista': lista,
                }
            }), 200

        # Consultar las propiedades
        db.cursor.execute("""
            SELECT
                p.id,
                p.codigo_propiedad as slug,
                p.titulo,
                p.precio,
                COALESCE('$' || TO_CHAR(p.precio, 'FM999,999,999,999'), '') as precio_texto,
                p.tipo_propiedad,
                p.ciudad,
                p.zona,
                p.area_construida,
                p.habitaciones,
                p.banos,
                p.parqueaderos,
                p.imagen_principal,
                p.imagen_principal as cover_image_url,
                p.estrato,
                p.administracion as admin_fee
            FROM propiedades p
            WHERE p.id = ANY(%s)
            ORDER BY array_position(%s, p.id)
        """, (property_ids, property_ids))

        properties = [dict(row) for row in db.cursor.fetchall()]

        return jsonify({
            'success': True,
            'data': {
                'id': selection['id'],
                'share_id': selection['share_id'],
                'properties': properties,
                'created_at': selection['created_at'].isoformat() if selection['created_at'] else None,
                'agent': agent_info,
                'lista': lista,
            }
        }), 200

    except Exception as e:
        print(f"❌ Error en get_selection: {e}")
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if db:
            db.disconnect()


@shared_selections_bp.route('/<share_id>/interes', methods=['POST'])
def interes_cliente(share_id: str):
    """
    POST /api/shared-selections/:share_id/interes  {propiedad_id, interes: "si"|"no", motivo?}

    Solo para el link de la lista de un cliente: «Me interesa» / «No es para mí». Sin sesión
    (el link es del cliente); con límite por IP en main.py.
    """
    from src.services import clientes_service as cs
    d = request.get_json(silent=True) or {}
    pid = str(d.get('propiedad_id') or '').strip()
    if not pid.isdigit():
        return jsonify({'success': False, 'error': 'Falta el inmueble'}), 400
    try:
        r = cs.responder_desde_lista(share_id, int(pid), str(d.get('interes') or ''), d.get('motivo'))
        return jsonify({'success': True, 'data': r})
    except cs.ClienteError as e:
        return jsonify({'success': False, 'error': e.mensaje, 'code': e.codigo}), 404 if e.codigo == 'no_encontrado' else 400
    except Exception as e:
        print(f"❌ Error en interes_cliente: {e}")
        traceback.print_exc()
        return jsonify({'success': False, 'error': 'Error en el servidor'}), 500


@shared_selections_bp.route('/<share_id>/pdf', methods=['GET'])
def generate_pdf(share_id: str):
    """
    GET /api/shared-selections/:share_id/pdf

    Generates and returns a PDF proposal for the shared property selection.
    Returns binary PDF file with Content-Disposition: attachment.
    """
    db = None
    try:
        db = get_db()

        # Get selection with agent info
        db.cursor.execute("""
            SELECT
                s.id,
                s.share_id,
                s.property_ids,
                s.user_id,
                cu.nombre as agent_name,
                CASE WHEN cu.telefono_verificado THEN cu.telefono END as agent_phone
            FROM shared_property_selections s
            LEFT JOIN chat_users cu ON s.user_id = cu.id
            WHERE s.share_id = %s
            AND (s.expires_at IS NULL OR s.expires_at > CURRENT_TIMESTAMP)
        """, (share_id,))

        selection = db.cursor.fetchone()

        if not selection:
            return jsonify({'success': False, 'error': 'Seleccion no encontrada o expirada'}), 404

        property_ids = selection['property_ids']
        if not property_ids:
            return jsonify({'success': False, 'error': 'No hay propiedades en esta seleccion'}), 400

        # Deduplicate property_ids preserving order
        seen = set()
        unique_ids = []
        for pid in property_ids:
            if pid not in seen:
                seen.add(pid)
                unique_ids.append(pid)
        property_ids = unique_ids[:30]

        # Build agent info
        agent_info = None
        if selection.get('user_id'):
            agent_info = {
                'name': selection.get('agent_name') or 'Fynder',
                'phone': selection.get('agent_phone') or '',
            }

        # Get properties with extended fields for PDF
        db.cursor.execute("""
            SELECT
                p.id,
                p.titulo,
                p.precio,
                p.ciudad,
                p.zona,
                p.area_construida,
                p.habitaciones,
                p.banos,
                p.parqueaderos,
                p.imagen_principal,
                p.tipo_propiedad,
                p.estrato,
                p.descripcion,
                p.administracion
            FROM propiedades p
            WHERE p.id = ANY(%s)
            ORDER BY array_position(%s, p.id)
        """, (property_ids, property_ids))

        properties = [dict(row) for row in db.cursor.fetchall()]
        # Las descripciones scrapeadas traen a veces el teléfono del captador.
        from src.services.redact import redact_phones
        for p in properties:
            p['descripcion'] = redact_phones(p.get('descripcion'), cut_signatures=True)

        if not properties:
            return jsonify({'success': False, 'error': 'No se encontraron propiedades'}), 404

        # Build intuitive filename from location
        locations = set()
        for p in properties:
            zona = p.get('zona')
            if zona:
                locations.add(zona)
            elif p.get('ciudad'):
                locations.add(p['ciudad'])
        if locations:
            loc_name = list(locations)[0].replace(' ', '_')
            allowed = set('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_áéíóúÁÉÍÓÚñÑ')
            loc_name = ''.join(ch for ch in loc_name if ch in allowed)
            if len(loc_name) > 30:
                loc_name = loc_name[:30]
            filename = f"Propuesta_{loc_name}_{len(properties)}_propiedades.pdf"
        else:
            filename = f"Propuesta_{len(properties)}_propiedades.pdf"

        # Generate PDF
        generator = PropertyPDFGenerator(properties, agent_info, share_id)
        pdf_buffer = generator.generate()

        return send_file(
            pdf_buffer,
            mimetype='application/pdf',
            as_attachment=True,
            download_name=filename
        )

    except Exception as e:
        print(f"❌ Error en generate_pdf: {e}")
        traceback.print_exc()
        return jsonify({'success': False, 'error': str(e)}), 500
    finally:
        if db:
            db.disconnect()
