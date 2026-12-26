"""Words the agent says, in four languages, and language detection.
Every reply is a fixed template, so the agent can never promise a discount or refund.
Hindi, Hinglish and Tamil text needs a check by a native speaker."""
import re

LANGS = ("en", "hinglish", "hi", "ta")

SLOT_NAMES = {
    "en": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
    "hinglish": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
    "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"},
    "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"},
}

T = {
"en": {
    "hello": "Hi {name}, this is Dellivery.",
    "fail_not_reachable": "We tried to deliver your {brand} order ({item}) but could not reach you.",
    "fail_address": "We could not deliver your {brand} order ({item}) because of an address problem.",
    "fail_future": "You asked for a later delivery of your {brand} order ({item}).",
    "fail_refused": "Your {brand} order ({item}) was refused at the door.",
    "fail_cod": "We could not deliver your {brand} order ({item}) because the cash was not ready.",
    "q_day_slot": "When should we deliver? Send a day (today to 3 days ahead, no Sundays) and a time: morning, afternoon or evening.",
    "q_day": "Which day should we deliver? Today to 3 days ahead, no Sundays.",
    "q_slot": "Which time suits you: morning, afternoon or evening?",
    "q_address": "Please send the full address: house number, street, a landmark and the pincode.",
    "q_landmark": "Please also send a landmark near the address.",
    "q_pincode": "Please send the 6-digit pincode.",
    "q_refused": "Do you still want this order? We can deliver again (send a day and time), or return it to the seller.",
    "q_cod": "You can pay online now (reply ONLINE), or choose a new delivery day and time (today to 3 days ahead, no Sundays).",
    "bad_day": "We cannot deliver on that day. Please choose a day from today to 3 days ahead, not a Sunday.",
    "bad_pincode": "We cannot use the pincode {pincode}. Please send a correct 6-digit pincode that we deliver to.",
    "confirm_reattempt": "Please confirm: we will deliver on {date} in the {slot}. Reply YES to confirm or NO to change.",
    "confirm_address": "Please confirm the new address: {line1}, near {landmark}, pincode {pincode}. Reply YES to confirm or NO to change.",
    "confirm_prepaid": "Please confirm: switch this order to online payment. We will send you a payment link. Reply YES or NO.",
    "confirm_rto": "Please confirm: you do not want this order and we should return it to the seller. Reply YES or NO.",
    "done_reattempt": "Done. We will deliver on {date} in the {slot}.",
    "done_address": "Done. Your address is updated: {line1}, near {landmark}, pincode {pincode}. We will use it for the next delivery attempt.",
    "done_prepaid": "This order is now set to online payment. Pay here: {link}",
    "done_prepaid_nolink": "This order is now set to online payment. We will send the payment link shortly.",
    "done_rto": "Understood. We will return the order to the seller. Thank you.",
    "optout": "You have been unsubscribed. We will not message you again.",
    "close_polite": "We are sorry for the trouble. We have not changed anything. Our support team will contact you if needed.",
    "redirect": "I can only help with your delivery.",
    "no_promise": "I am sorry, I cannot offer discounts or refunds. I can arrange a new delivery or return the order.",
    "unclear": "Sorry, I did not understand.",
    "handoff": "Thank you. Our team will contact you shortly.",
    "reminder": "Reminder: we are still waiting for your reply.",
    "write_pending": "We are saving your request. We will confirm shortly.",
    "write_failed": "Sorry, we could not complete this right now. Our team will contact you.",
    "already_done": "This request is already done. Our team will contact you if you want a change.",
},
"hinglish": {
    "hello": "Hi {name}, Dellivery se baat kar rahe hain.",
    "fail_not_reachable": "Hum aapka {brand} ka order ({item}) dene aaye the, par aap se contact nahi ho paya.",
    "fail_address": "Address ki problem ki wajah se aapka {brand} ka order ({item}) deliver nahi ho paya.",
    "fail_future": "Aapne apna {brand} ka order ({item}) baad me deliver karne ko kaha tha.",
    "fail_refused": "Aapka {brand} ka order ({item}) darwaze par refuse ho gaya.",
    "fail_cod": "Cash ready na hone ki wajah se aapka {brand} ka order ({item}) deliver nahi ho paya.",
    "q_day_slot": "Hum kab deliver karein? Din batayein (aaj se 3 din tak, Sunday nahi) aur time: morning, afternoon ya evening.",
    "q_day": "Kis din deliver karein? Aaj se 3 din tak, Sunday nahi.",
    "q_slot": "Kaunsa time theek rahega: morning, afternoon ya evening?",
    "q_address": "Please poora address bhejein: ghar ka number, street, ek landmark aur pincode.",
    "q_landmark": "Please address ke paas ka ek landmark bhi bhejein.",
    "q_pincode": "Please 6 digit ka pincode bhejein.",
    "q_refused": "Kya aapko yeh order abhi bhi chahiye? Hum dobara deliver kar sakte hain (din aur time batayein), ya seller ko return kar sakte hain.",
    "q_cod": "Aap abhi online pay kar sakte hain (ONLINE likhein), ya naya delivery din aur time chunein (aaj se 3 din tak, Sunday nahi).",
    "bad_day": "Us din delivery nahi ho sakti. Please aaj se 3 din ke andar, Sunday ke alawa koi din chunein.",
    "bad_pincode": "Hum pincode {pincode} use nahi kar sakte. Please sahi 6 digit ka pincode bhejein jahan hum deliver karte hain.",
    "confirm_reattempt": "Please confirm karein: hum {date} ko {slot} me deliver karenge. Confirm ke liye YES, badalne ke liye NO likhein.",
    "confirm_address": "Naya address confirm karein: {line1}, {landmark} ke paas, pincode {pincode}. Confirm ke liye YES, badalne ke liye NO likhein.",
    "confirm_prepaid": "Please confirm karein: is order ko online payment par badalna hai. Hum payment link bhejenge. YES ya NO.",
    "confirm_rto": "Please confirm karein: aapko yeh order nahi chahiye aur seller ko return karna hai. YES ya NO.",
    "done_reattempt": "Ho gaya. Hum {date} ko {slot} me deliver karenge.",
    "done_address": "Address update ho gaya: {line1}, {landmark} ke paas, pincode {pincode}. Agle delivery attempt me yehi use hoga.",
    "done_prepaid": "Yeh order ab online payment par hai. Yahan pay karein: {link}",
    "done_prepaid_nolink": "Yeh order ab online payment par hai. Payment link jaldi bheja jayega.",
    "done_rto": "Samajh gaye. Hum order seller ko return kar denge. Dhanyavaad.",
    "optout": "Aapko unsubscribe kar diya gaya hai. Ab hum aapko message nahi bhejenge.",
    "close_polite": "Takleef ke liye maafi. Humne kuch change nahi kiya hai. Zaroorat ho to hamari support team aapse contact karegi.",
    "redirect": "Main sirf aapki delivery me madad kar sakta hoon.",
    "no_promise": "Maaf kijiye, main discount ya refund ka vaada nahi kar sakta. Main nayi delivery arrange kar sakta hoon ya order return kar sakta hoon.",
    "unclear": "Maaf kijiye, main samajh nahi paya.",
    "handoff": "Dhanyavaad. Hamari team jaldi aapse contact karegi.",
    "reminder": "Reminder: hum aapke reply ka intezaar kar rahe hain.",
    "write_pending": "Hum aapki request save kar rahe hain. Jaldi confirm karenge.",
    "write_failed": "Maaf kijiye, abhi yeh complete nahi ho paya. Hamari team aapse contact karegi.",
    "already_done": "Yeh request pehle hi ho chuki hai. Change chahiye to hamari team aapse contact karegi.",
},
"hi": {
    "hello": "नमस्ते {name}, यह Dellivery है।",
    "fail_not_reachable": "हम आपका {brand} का ऑर्डर ({item}) देने आए थे, पर आपसे संपर्क नहीं हो सका।",
    "fail_address": "पते की समस्या के कारण आपका {brand} का ऑर्डर ({item}) डिलीवर नहीं हो सका।",
    "fail_future": "आपने अपना {brand} का ऑर्डर ({item}) बाद में डिलीवर करने को कहा था।",
    "fail_refused": "आपका {brand} का ऑर्डर ({item}) दरवाज़े पर लेने से मना कर दिया गया।",
    "fail_cod": "नकद तैयार न होने के कारण आपका {brand} का ऑर्डर ({item}) डिलीवर नहीं हो सका।",
    "q_day_slot": "हम कब डिलीवर करें? दिन (आज से 3 दिन तक, रविवार को नहीं) और समय बताइए: सुबह, दोपहर या शाम।",
    "q_day": "किस दिन डिलीवर करें? आज से 3 दिन तक, रविवार को नहीं।",
    "q_slot": "कौन सा समय ठीक रहेगा: सुबह, दोपहर या शाम?",
    "q_address": "कृपया पूरा पता भेजिए: मकान नंबर, गली, पास की कोई पहचान (लैंडमार्क) और पिनकोड।",
    "q_landmark": "कृपया पते के पास का कोई लैंडमार्क भी भेजिए।",
    "q_pincode": "कृपया 6 अंकों का पिनकोड भेजिए।",
    "q_refused": "क्या आपको यह ऑर्डर अब भी चाहिए? हम दोबारा डिलीवर कर सकते हैं (दिन और समय बताइए), या इसे विक्रेता को लौटा सकते हैं।",
    "q_cod": "आप अभी ऑनलाइन भुगतान कर सकते हैं (ONLINE लिखिए), या नया डिलीवरी दिन और समय चुनिए (आज से 3 दिन तक, रविवार को नहीं)।",
    "bad_day": "उस दिन डिलीवरी नहीं हो सकती। कृपया आज से 3 दिन के भीतर, रविवार के अलावा कोई दिन चुनिए।",
    "bad_pincode": "हम पिनकोड {pincode} का उपयोग नहीं कर सकते। कृपया सही 6 अंकों का पिनकोड भेजिए, जहाँ हम डिलीवर करते हैं।",
    "confirm_reattempt": "कृपया पुष्टि कीजिए: हम {date} को {slot} में डिलीवर करेंगे। पुष्टि के लिए YES, बदलने के लिए NO लिखिए।",
    "confirm_address": "कृपया नए पते की पुष्टि कीजिए: {line1}, {landmark} के पास, पिनकोड {pincode}। पुष्टि के लिए YES, बदलने के लिए NO लिखिए।",
    "confirm_prepaid": "कृपया पुष्टि कीजिए: इस ऑर्डर को ऑनलाइन भुगतान पर बदलना है। हम पेमेंट लिंक भेजेंगे। YES या NO।",
    "confirm_rto": "कृपया पुष्टि कीजिए: आपको यह ऑर्डर नहीं चाहिए और इसे विक्रेता को लौटाना है। YES या NO।",
    "done_reattempt": "हो गया। हम {date} को {slot} में डिलीवर करेंगे।",
    "done_address": "पता अपडेट हो गया: {line1}, {landmark} के पास, पिनकोड {pincode}। अगली डिलीवरी कोशिश में यही इस्तेमाल होगा।",
    "done_prepaid": "यह ऑर्डर अब ऑनलाइन भुगतान पर है। यहाँ भुगतान कीजिए: {link}",
    "done_prepaid_nolink": "यह ऑर्डर अब ऑनलाइन भुगतान पर है। पेमेंट लिंक जल्द भेजा जाएगा।",
    "done_rto": "समझ गए। हम ऑर्डर विक्रेता को लौटा देंगे। धन्यवाद।",
    "optout": "आपको सूची से हटा दिया गया है। अब हम आपको संदेश नहीं भेजेंगे।",
    "close_polite": "असुविधा के लिए खेद है। हमने कोई बदलाव नहीं किया है। ज़रूरत हो तो हमारी सहायता टीम आपसे संपर्क करेगी।",
    "redirect": "मैं केवल आपकी डिलीवरी में मदद कर सकता हूँ।",
    "no_promise": "क्षमा कीजिए, मैं छूट या रिफंड का वादा नहीं कर सकता। मैं नई डिलीवरी करा सकता हूँ या ऑर्डर वापस भिजवा सकता हूँ।",
    "unclear": "क्षमा कीजिए, मैं समझ नहीं पाया।",
    "handoff": "धन्यवाद। हमारी टीम जल्द आपसे संपर्क करेगी।",
    "reminder": "याद दिलाना: हमें आपके जवाब का इंतज़ार है।",
    "write_pending": "हम आपका अनुरोध सहेज रहे हैं। जल्द ही पुष्टि करेंगे।",
    "write_failed": "क्षमा कीजिए, अभी यह पूरा नहीं हो सका। हमारी टीम आपसे संपर्क करेगी।",
    "already_done": "यह अनुरोध पहले ही पूरा हो चुका है। बदलाव चाहिए तो हमारी टीम आपसे संपर्क करेगी।",
},
"ta": {
    "hello": "வணக்கம் {name}, இது Dellivery.",
    "fail_not_reachable": "உங்கள் {brand} ஆர்டரை ({item}) டெலிவரி செய்ய வந்தோம், ஆனால் உங்களை தொடர்பு கொள்ள முடியவில்லை.",
    "fail_address": "முகவரி சிக்கல் காரணமாக உங்கள் {brand} ஆர்டரை ({item}) டெலிவரி செய்ய முடியவில்லை.",
    "fail_future": "உங்கள் {brand} ஆர்டரை ({item}) பிறகு டெலிவரி செய்யக் கேட்டிருந்தீர்கள்.",
    "fail_refused": "உங்கள் {brand} ஆர்டர் ({item}) வாசலில் மறுக்கப்பட்டது.",
    "fail_cod": "பணம் தயாராக இல்லாததால் உங்கள் {brand} ஆர்டரை ({item}) டெலிவரி செய்ய முடியவில்லை.",
    "q_day_slot": "எப்போது டெலிவரி செய்யலாம்? நாள் (இன்று முதல் 3 நாட்கள் வரை, ஞாயிறு தவிர) மற்றும் நேரம்: காலை, மதியம் அல்லது மாலை என்று சொல்லுங்கள்.",
    "q_day": "எந்த நாள் டெலிவரி செய்யலாம்? இன்று முதல் 3 நாட்கள் வரை, ஞாயிறு தவிர.",
    "q_slot": "எந்த நேரம் வசதி: காலை, மதியம் அல்லது மாலை?",
    "q_address": "முழு முகவரியை அனுப்புங்கள்: வீட்டு எண், தெரு, அடையாள இடம் (landmark) மற்றும் பின்கோடு.",
    "q_landmark": "முகவரிக்கு அருகிலுள்ள அடையாள இடத்தையும் (landmark) அனுப்புங்கள்.",
    "q_pincode": "6 இலக்க பின்கோடை அனுப்புங்கள்.",
    "q_refused": "இந்த ஆர்டர் இன்னும் வேண்டுமா? மீண்டும் டெலிவரி செய்யலாம் (நாள், நேரம் சொல்லுங்கள்) அல்லது விற்பனையாளருக்கு திருப்பி அனுப்பலாம்.",
    "q_cod": "இப்போதே ஆன்லைனில் செலுத்தலாம் (ONLINE என பதில் அனுப்புங்கள்), அல்லது புதிய டெலிவரி நாள், நேரத்தைத் தேர்வு செய்யுங்கள் (இன்று முதல் 3 நாட்கள், ஞாயிறு தவிர).",
    "bad_day": "அந்த நாளில் டெலிவரி செய்ய முடியாது. இன்று முதல் 3 நாட்களுக்குள், ஞாயிறு அல்லாத நாளைத் தேர்வு செய்யுங்கள்.",
    "bad_pincode": "{pincode} என்ற பின்கோடை பயன்படுத்த முடியாது. நாங்கள் டெலிவரி செய்யும் சரியான 6 இலக்க பின்கோடை அனுப்புங்கள்.",
    "confirm_reattempt": "உறுதி செய்யுங்கள்: {date} அன்று {slot} டெலிவரி செய்வோம். உறுதிப்படுத்த YES, மாற்ற NO என பதிலளிக்கவும்.",
    "confirm_address": "புதிய முகவரியை உறுதி செய்யுங்கள்: {line1}, {landmark} அருகில், பின்கோடு {pincode}. உறுதிப்படுத்த YES, மாற்ற NO என பதிலளிக்கவும்.",
    "confirm_prepaid": "உறுதி செய்யுங்கள்: இந்த ஆர்டரை ஆன்லைன் கட்டணத்திற்கு மாற்றுகிறோம். பணம் செலுத்தும் இணைப்பை அனுப்புவோம். YES அல்லது NO.",
    "confirm_rto": "உறுதி செய்யுங்கள்: இந்த ஆர்டர் வேண்டாம், விற்பனையாளருக்கு திருப்பி அனுப்ப வேண்டும். YES அல்லது NO.",
    "done_reattempt": "சரி. {date} அன்று {slot} டெலிவரி செய்வோம்.",
    "done_address": "முகவரி புதுப்பிக்கப்பட்டது: {line1}, {landmark} அருகில், பின்கோடு {pincode}. அடுத்த டெலிவரி முயற்சிக்கு இதைப் பயன்படுத்துவோம்.",
    "done_prepaid": "இந்த ஆர்டர் ஆன்லைன் கட்டணத்திற்கு மாற்றப்பட்டது. இங்கே செலுத்துங்கள்: {link}",
    "done_prepaid_nolink": "இந்த ஆர்டர் ஆன்லைன் கட்டணத்திற்கு மாற்றப்பட்டது. பணம் செலுத்தும் இணைப்பை விரைவில் அனுப்புவோம்.",
    "done_rto": "புரிந்தது. ஆர்டரை விற்பனையாளருக்கு திருப்பி அனுப்புவோம். நன்றி.",
    "optout": "நீங்கள் குழுவிலகிவிட்டீர்கள். இனி உங்களுக்கு செய்தி அனுப்ப மாட்டோம்.",
    "close_polite": "சிரமத்திற்கு வருந்துகிறோம். நாங்கள் எதையும் மாற்றவில்லை. தேவைப்பட்டால் எங்கள் ஆதரவு குழு உங்களை தொடர்பு கொள்ளும்.",
    "redirect": "உங்கள் டெலிவரி தொடர்பாக மட்டுமே என்னால் உதவ முடியும்.",
    "no_promise": "மன்னிக்கவும், தள்ளுபடி அல்லது பணத்தைத் திரும்பத் தருவது குறித்து என்னால் உறுதி அளிக்க முடியாது. புதிய டெலிவரி ஏற்பாடு செய்யலாம் அல்லது ஆர்டரை திருப்பி அனுப்பலாம்.",
    "unclear": "மன்னிக்கவும், எனக்குப் புரியவில்லை.",
    "handoff": "நன்றி. எங்கள் குழு விரைவில் உங்களை தொடர்பு கொள்ளும்.",
    "reminder": "நினைவூட்டல்: உங்கள் பதிலுக்காக காத்திருக்கிறோம்.",
    "write_pending": "உங்கள் கோரிக்கையை சேமிக்கிறோம். விரைவில் உறுதி செய்வோம்.",
    "write_failed": "மன்னிக்கவும், இப்போது இதை முடிக்க முடியவில்லை. எங்கள் குழு உங்களை தொடர்பு கொள்ளும்.",
    "already_done": "இந்தக் கோரிக்கை ஏற்கனவே முடிந்தது. மாற்றம் தேவையென்றால் எங்கள் குழு உங்களை தொடர்பு கொள்ளும்.",
},
}

PREFERRED = {"en": "en", "hi": "hi", "ta": "ta", "hinglish": "hinglish"}
HINGLISH_WORDS = {
    "haan", "han", "nahi", "nahin", "nhi", "kal", "parso", "parson", "aaj", "subah", "sham", "shaam", "dopahar",
    "mera", "meri", "mere", "hai", "hain", "kya", "aap", "karo", "kar", "kijiye", "bhej", "bhejna", "bhejo", "ghar",
    "theek", "thik", "sahi", "galat", "paas", "chahiye", "pata", "ji", "bilkul", "kyun", "kab", "abhi", "baad",
    "dobara", "wapas", "mat", "karna", "dena", "toh", "lunga", "lungi", "tha", "thi", "raha", "rahe", "yaar", "bhai", "paise",
}


def from_preferred(value):
    return PREFERRED.get((value or "").lower(), "en")


def detect(text):
    """Language of one message, or None when it is too short or neutral to tell."""
    if re.search(r"[\u0B80-\u0BFF]", text):
        return "ta"
    if re.search(r"[\u0900-\u097F]", text):
        return "hi"
    words = re.findall(r"[a-z']+", text.lower())
    if any(w in HINGLISH_WORDS for w in words):
        return "hinglish"
    return "en" if len(words) >= 2 else None


def t(lang, key, **params):
    template = T.get(lang, T["en"]).get(key) or T["en"][key]
    return template.format(**params)
