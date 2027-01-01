// The texts of the demo, laid over en.js and nl.js by ../demoApi.js. Apart from them, so the app itself does not
// carry these.
export default {
  en: {
    'demo.label': 'Demo with public-domain photos',
    'demo.credits': 'Picture credits',
    'demo.search': 'Search by meaning',
    'demo.choose': { one: '{n} prepared search', other: '{n} prepared searches' },
    'error.bad_query': 'The demo has no server, so it only knows the prepared searches in the list at the bottom.',
    'search.placeholder': 'Search the titles',
    'search.noCaption': 'No title contains this text. Or choose a prepared search at the bottom.',
    'search.inCaptions': { one: '{n} photo by its title', other: '{n} photos by their title' },
    'search.captionsFailed': 'The titles could not be loaded. The prepared searches at the bottom still work.',
  },
  nl: {
    'demo.label': 'Demo met foto’s uit het publieke domein',
    'demo.credits': 'Bronnen van de foto’s',
    'demo.search': 'Zoek op betekenis',
    'demo.choose': { one: '{n} voorbereide zoekopdracht', other: '{n} voorbereide zoekopdrachten' },
    'error.bad_query': 'De demo heeft geen server en kent dus alleen de voorbereide zoekopdrachten in de lijst onderaan.',
    'search.placeholder': 'Zoek in de titels',
    'search.noCaption': 'Geen titel bevat deze tekst. Of kies onderaan een voorbereide zoekopdracht.',
    'search.inCaptions': { one: '{n} foto op titel', other: '{n} foto’s op titel' },
    'search.captionsFailed': 'De titels konden niet geladen worden. De voorbereide zoekopdrachten onderaan werken nog.',
  },
};
