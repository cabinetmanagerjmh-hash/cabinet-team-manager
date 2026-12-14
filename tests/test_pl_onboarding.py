"""Pont Pennylane : payload et jetons à usage unique (livraison 1)."""


def test_construire_payload_mapping():
    from app.models import OnboardingDossier
    from app.integrations.pl_onboarding import construire_payload
    d = OnboardingDossier(nom_dossier='DUPONT ET FILS', nom_client='Dupont',
                          mail='contact@dupont.fr', telephone='0601020304',
                          etablissement='Paris', ec_chef_mission='M. Martin',
                          type_dossier='creation', honoraires_an=5400.0,
                          collab_comptable='A. B', collab_social='C. D',
                          collab_juridique=None)
    p = construire_payload(d)
    assert p['nom'] == 'Dupont'
    assert p['raison_sociale'] == 'DUPONT ET FILS'
    assert p['email'] == 'contact@dupont.fr'
    assert p['telephone'] == '0601020304'
    assert p['etablissement'] == 'Paris'
    assert p['expert_comptable'] == 'M. Martin'
    assert p['type_dossier'] == 'Création'
    assert p['honoraires_an'] == 5400.0
    assert p['collaborateurs'] == {'comptable': 'A. B', 'social': 'C. D', 'juridique': None}


def test_construire_payload_valeurs_vides():
    from app.models import OnboardingDossier
    from app.integrations.pl_onboarding import construire_payload
    d = OnboardingDossier(nom_dossier='SOLO', mail='   ', type_dossier='reprise')
    p = construire_payload(d)
    assert p['nom'] == 'SOLO'      # repli : nom_dossier quand nom_client est vide
    assert p['email'] is None      # espaces -> None, jamais de chaîne vide
    assert p['type_dossier'] == 'Reprise'


def test_jeton_aller_retour(flask_app):
    from app.integrations.pl_onboarding import creer_jeton, charger_jeton
    with flask_app.app_context():
        tok = creer_jeton(42, 7, {'nom': 'Test'})
        obj = charger_jeton(tok)
        assert obj['dossier_onb_id'] == 42
        assert obj['user_id'] == 7
        assert obj['payload'] == {'nom': 'Test'}


def test_jeton_usage_unique(flask_app):
    from app.integrations.pl_onboarding import creer_jeton, charger_jeton
    with flask_app.app_context():
        tok = creer_jeton(1, 1, {'a': 1})
        assert charger_jeton(tok, consommer=True) is not None
        assert charger_jeton(tok) is None     # déjà consommé


def test_jeton_inconnu_none(flask_app):
    from app.integrations.pl_onboarding import charger_jeton
    with flask_app.app_context():
        assert charger_jeton('inexistant') is None


def test_jeton_expire_purge(flask_app):
    import json
    from datetime import datetime, timedelta
    from app import db
    from app.models import AppSetting
    from app.integrations.pl_onboarding import (JETON_PREFIX, charger_jeton,
                                                purger_jetons_expires)
    vieux = (datetime.utcnow() - timedelta(seconds=9999)).isoformat(timespec='seconds')
    with flask_app.app_context():
        db.session.add(AppSetting(cle=JETON_PREFIX + 'vieux', type_valeur='json',
                                  service='pennylane',
                                  valeur=json.dumps({'dossier_onb_id': 1, 'user_id': 1,
                                                     'cree_le': vieux, 'payload': {}})))
        db.session.commit()
        assert charger_jeton('vieux') is None     # expiré -> purgé à la lecture
        assert AppSetting.query.filter_by(cle=JETON_PREFIX + 'vieux').first() is None
        db.session.add(AppSetting(cle=JETON_PREFIX + 'vieux2', type_valeur='json',
                                  service='pennylane',
                                  valeur=json.dumps({'dossier_onb_id': 1, 'user_id': 1,
                                                     'cree_le': vieux, 'payload': {}})))
        db.session.commit()
        assert purger_jetons_expires() >= 1
