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
