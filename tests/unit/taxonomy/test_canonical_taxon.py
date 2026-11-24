from wild_catalog.identify_pipeline.prediction import CanonicalTaxon, Prediction
from wild_catalog.taxonomy.taxonomy_service import TaxonomyService
from wild_catalog.taxonomy.taxonomy_store import TaxonLineageEntry


class TaxonomyFixture:
    def get_accepted_taxon_id(self, taxon_id):
        return 200 if taxon_id == 100 else taxon_id

    def get_lineage(self, taxon_id):
        names = {100: "Oldgenus species", 200: "Newgenus species", 201: "Other species"}
        if taxon_id not in names:
            return ()
        return (TaxonLineageEntry(taxon_id, "species", names[taxon_id], names[taxon_id]),)

    def get_common_names(self, taxon_ids, language_preferences):
        return {taxon_id: language_preferences[0] for taxon_id in taxon_ids}


def test_synonym_and_accepted_name_share_canonical_identity_across_locales():
    service = TaxonomyService(TaxonomyFixture())
    synonym = service.enrich_prediction(
        Prediction(taxon_id=100, mapped_taxon_id=100, mapped_scientific_name="Oldgenus species"),
        common_name_language="en-US",
    )
    accepted = service.enrich_prediction(
        Prediction(taxon_id=200, mapped_taxon_id=200, mapped_scientific_name="Newgenus species"),
        common_name_language="fr-FR",
    )
    assert synonym.canonical_taxon == accepted.canonical_taxon == CanonicalTaxon("inaturalist", 200)
    assert synonym.taxonomy_common_names != accepted.taxonomy_common_names


def test_legacy_numeric_fallback_is_not_canonical_even_when_id_exists():
    result = TaxonomyService(TaxonomyFixture()).enrich_prediction(Prediction(taxon_id=200))
    assert result.accepted_taxon_id == 200
    assert result.canonical_taxon is None


def test_name_mismatch_in_fuzzy_lookup_is_not_canonical():
    prediction = Prediction(
        taxon_id=201, mapped_taxon_id=201, mapped_scientific_name="Newgenus species",
    )
    assert TaxonomyService(TaxonomyFixture()).enrich_prediction(prediction).canonical_taxon is None


def test_missing_lineage_clears_stale_canonical_identity():
    prediction = Prediction(
        taxon_id=999, mapped_taxon_id=999, canonical_taxon=CanonicalTaxon("inaturalist", 999),
    )
    assert TaxonomyService(TaxonomyFixture()).enrich_prediction(prediction).canonical_taxon is None
