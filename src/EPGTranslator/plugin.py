# -*- coding: utf-8 -*-
#
import json
import re
import time
import os
import traceback
import weakref

# Python3 version
from urllib.parse import quote, unquote, urlencode
from urllib.request import Request, urlopen

from twisted.internet import reactor

import NavigationInstance
from Components.ActionMap import ActionMap, HelpableActionMap
from Components.config import (config, ConfigSubsection,
 ConfigSelection, ConfigInteger, ConfigBoolean, ConfigPassword)
from Components.Label import Label
from Components.Language import language
from Components.ScrollLabel import ScrollLabel
from Components.ServiceEventTracker import ServiceEventTracker
from Components.Sources.EventInfo import EventInfo
from Components.Sources.StaticText import StaticText
from enigma import eEPGCache, eServiceReference, eTimer, iPlayableService, iServiceInformation
from Plugins.Plugin import PluginDescriptor
from Screens.EventView import EventViewBase
from Screens.HelpMenu import HelpableScreen
from Screens.InfoBar import InfoBar
from Screens.MessageBox import MessageBox
from Screens.Screen import Screen
from Screens.Setup import Setup
from Screens.VirtualKeyBoard import VirtualKeyBoard
from ServiceReference import ServiceReference
from Tools.Directories import resolveFilename, SCOPE_CONFIG

from .AutoflushCache import AutoflushCache

# Get the skin settings etc.
# These are defined wrt a FullHD setting, and will be scaled if
# the actual resolution differs.
#
from .Skin import MySD

# for localized messages
from . import _, __version__, PluginLanguageDomain

EPGTrans_vers = __version__

# Useful constants for EPG fetching.
#
#   B = Event Begin Time
#   D = Event Duration
#   T = Event Title
#   S = Event Short Description
#   E = Event Extended Description
#   I = Event Id
#   N = Service Name

EPG_OPTIONS = 'BDTSEINX'    # X is not a returned-value setting

# Now split this into mnemonic indices, skipping any X
# Then we can use epg_T etc... and means that any change to EPG_OPTIONS
# is automatically handled
#
ci = 0
for i in range(len(EPG_OPTIONS)):
    if EPG_OPTIONS[i] == 'X':
        continue
    exec("epg_%s = %d" % (EPG_OPTIONS[i], ci))  # FIME : Refactor to not used exec
    ci += 1
epg_PB = ci  # Extra index for Playback Begin time.

# -*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-
# Configuration settings.
#
# The list of available languages (sorted alphabetically)
#
langs = [
('af', _('Afrikaans')), ('sq', _('Albanian')), ('ar', _('Arabic')),
('az', _('Azerbaijani')), ('eu', _('Basque')), ('be', _('Belarusian')),
('bs', _('Bosnian')), ('bg', _('Bulgarian')), ('ca', _('Catalan')),
('ceb', _('Cebuano')), ('hr', _('Croatian')), ('cs', _('Czech')),
('da', _('Danish')), ('nl', _('Dutch')), ('en', _('English')),
('et', _('Estonian')), ('tl', _('Filipino')), ('fi', _('Finnish')),
('fr', _('French')), ('gl', _('Galician')), ('de', _('German')),
('el', _('Greek')), ('ht', _('Haitian Creole')), ('hu', _('Hungarian')),
('is', _('Icelandic')), ('id', _('Indonesian')), ('ga', _('Irish')),
('it', _('Italian')), ('jw', _('Javanese')), ('lv', _('Latvian')),
('lt', _('Lithuanian')), ('mk', _('Macedonian')), ('ms', _('Malay')),
('mt', _('Maltese')), ('no', _('Norwegian')), ('fa', _('Persian')),
('pl', _('Polish')), ('pt', _('Portuguese')), ('ro', _('Romanian')),
('ru', _('Russian')), ('sr', _('Serbian')), ('sk', _('Slovak')),
('sl', _('Slovenian')), ('es', _('Spanish')), ('sw', _('Swahili')),
('sv', _('Swedish')), ('tr', _('Turkish')), ('uk', _('Ukrainian')),
('ur', _('Urdu')), ('vi', _('Vietnamese')), ('cy', _('Welsh'))
]
# Sort this list using the user's default language.
#
langs = sorted(langs, key=lambda x: x[1])

rtol = {'ar', 'fa', 'ur'}


def get_lang(index):
    for lang in langs:
        if lang[0] == index:
            return lang[1]
    return "Unknown"


# Source has an auto option in first place on the list
#
config.plugins.translator = ConfigSubsection()

# So we can use this to simplify (shorten) the rest of the code
#
CfgPlTr = config.plugins.translator

CfgPlTr.source = ConfigSelection(default='auto', choices=[('auto', _('Detect Language'))] + langs[:])

# Destination has no auto...
#
CfgPlTr.destination = ConfigSelection(default='en', choices=langs)
CfgPlTr.alternate = ConfigSelection(default='en', choices=langs)
CfgPlTr.start_EV_trans = ConfigBoolean(default=False)
CfgPlTr.timeout_hr = ConfigInteger(0, (0, 350))
CfgPlTr.showsource = ConfigSelection(default='yes', choices=[('yes', _('Yes')), ('no', _('No'))])
CfgPlTr.showtrace = ConfigBoolean(default=False)
CfgPlTr.infobar = ConfigBoolean(default=False)
CfgPlTr.prefetch = ConfigInteger(4, (0, 9))
CfgPlTr.deepl_key = ConfigPassword(default='', fixed_size=False)

curr_dest = CfgPlTr.destination.getValue()


# Use a changed destination language at once, not only after a restart.
#
def sync_curr_dest(configElement):
    global curr_dest
    curr_dest = configElement.getValue()


CfgPlTr.destination.addNotifier(sync_curr_dest, initial_call=False)

# Now we have the config vars, create an AutoflushCache to hold the
# translations. We are storing tuples, so give a suitable null_return
#
AfCache = AutoflushCache(CfgPlTr.timeout_hr.getValue(), null_return=(None, None))

# The cache survives a restart in this file. It is written when enigma2
# stops, and at most every half an hour to spare the flash memory.
#
cache_file = resolveFilename(SCOPE_CONFIG, 'epgtranslator.cache')
cache_saved = 0


# -*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-
# Global functions
#

# ==================================================================
# Interpolate dynamic values using {xxx}.
# Used for skins, where time formats may contain %H:%M etc...,
# making % replacements a bit messy
#


def applySkinVars(skin, dict):
    for key in list(dict.keys()):   # Py3 needs the list, Py2 is OK with it
        try:
            skin = skin.replace('{' + key + '}', dict[key])
        except Exception as e:
            print(e, '@key=', key)
    return skin

# ==================================================================
# A function to make a call to Google translate
# It may be dealing with only a sub-text of the original as
# DO_translation() will be splitting and long text and making
# multiple calls here.
# Spilt from DO_translation() to make the code more readable, and hence
# more easily maintained.
# This is the only code to know about the Web calls and the structure of
# the returned data.
#
# The former https://translate.google.com/m page now redirects to a
# captcha (HTTP 429), so use the JSON interfaces.
# Each of them is only reliable with one method: the first one is often
# refused (429) for GET, the second one always for POST.
#


last_fetch = 0          # Leave some time between two calls


def fetch_json(url, params, post, headers=()):
    global last_fetch
    delay = last_fetch + 0.3 - time.monotonic()
    if delay > 0:
        time.sleep(delay)
    last_fetch = time.monotonic()

    query = urlencode(params, doseq=True)
    if post:
        request = Request(url, data=query.encode('utf-8'))
    else:
        request = Request(url + '?' + query)
    request.add_header('User-Agent', 'Mozilla/5.0')
    for (name, value) in headers:
        request.add_header(name, value)
    with urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode('utf-8'))


# The result is a list of sentences: [[["translated", "original", ...], ...], ...]
#
def translate_gtx(text, source, dest):
    params = {'client': 'gtx', 'sl': source, 'tl': dest, 'dt': 't', 'q': text}
    data = fetch_json('https://translate.googleapis.com/translate_a/single', params, True)
    return ''.join(part[0] for part in data[0] if part and part[0])


# The result is ["translated"], or [["translated", "detected language"]]
# for an automatic source language.
#
def translate_clients5(text, source, dest):
    params = {'client': 'dict-chrome-ex', 'sl': source, 'tl': dest, 'q': text}
    data = fetch_json('https://clients5.google.com/translate_a/t', params, False)
    return data[0] if isinstance(data[0], str) else data[0][0]


# MyMemory (no key needed) is the last resort if Google refuses to work.
# It only takes 500 characters at once and a limited amount per day, so
# send the text in pieces that end at a line, a sentence or a word.
#
mymemory_split = re.compile(r'.{1,450}(?:\n|$)|.{1,449}[.!?]\s|.{1,449}\s|.{1,450}', flags=re.S)


def translate_mymemory(text, source, dest):
    langpair = ('Autodetect' if source == 'auto' else source) + '|' + dest
    result = ''
    for piece in mymemory_split.findall(text):
        core = piece.strip()
        if core:
            data = fetch_json('https://api.mymemory.translated.net/get', {'q': core, 'langpair': langpair}, False)
            if str(data['responseStatus']) != '200':
                raise ValueError(data.get('responseDetails'))
            start = piece.index(core)
            piece = piece[:start] + data['responseData']['translatedText'] + piece[start + len(core):]
        result += piece
    return result


# DeepL needs an account, and is used first if its key is set.
# The texts between the separators (see sepline) are sent as a list.
#
deepl_langs = {'en': 'EN-GB', 'no': 'NB', 'pt': 'PT-PT'}


def translate_deepl(text, source, dest):
    key = CfgPlTr.deepl_key.getValue().strip()
    pieces = re.split(r'(^\*{3,}\n)', text, flags=re.M)   # Each second one is a separator
    texts = [i for i in range(0, len(pieces), 2) if pieces[i].strip()]
    params = {'text': [pieces[i].strip() for i in texts], 'target_lang': deepl_langs.get(dest, dest.upper())}
    if source != 'auto':
        params['source_lang'] = 'NB' if source == 'no' else source.upper()
    host = 'api-free.deepl.com' if key.endswith(':fx') else 'api.deepl.com'
    data = fetch_json('https://%s/v2/translate' % host, params, True, [('Authorization', 'DeepL-Auth-Key ' + key)])
    for (i, translation) in zip(texts, data['translations'], strict=True):
        pieces[i] = translation['text'] + ('\n' if pieces[i].endswith('\n') else '')
    return ''.join(pieces)


# A service that refuses to work is the last choice for ten minutes.
#
service_pause = {}      # function -> end of the pause


def reset_services(configElement):
    service_pause.clear()


CfgPlTr.deepl_key.addNotifier(reset_services, initial_call=False)


# Translate nothing in advance in the meantime: the others have small quotas.
#
def service_refused():
    return any(end > time.monotonic() for end in list(service_pause.values()))


def PART_translate(enc_text, source, dest):
    text = unquote(enc_text)
    services = [translate_gtx, translate_clients5, translate_mymemory]
    if CfgPlTr.deepl_key.getValue().strip():
        services.insert(0, translate_deepl)
    services.sort(key=lambda service: service_pause.get(service, 0) > time.monotonic())
    for translate in services:
        try:
            newtext = translate(text, source, dest)
            if newtext:
                return (False, newtext)
# Don't bother to distinguish error, just try the next one...
#
        except Exception as e:
            print('[EPGTranslator-Plugin] %s, %s: "%s"' % (translate.__name__, type(e).__name__, e))
            if isinstance(e, OSError) and getattr(e, 'code', 0) != 400:     # 400: language not supported
                service_pause[translate] = time.monotonic() + 600
            if CfgPlTr.showtrace.getValue():
                traceback.print_exc()
    return (True, '')


# ==================================================================
# We need to split on ".<whitespace>" and "<whitespace>", whilst
# remembering what the actual splitter was.
# So create the text patterns once.
#
enc_wspace = ''
enc_space = ''
nenc_sep = ''
for c in ([" ", "\n", "\t"]):   # Actually .<ws>
    enc_wspace = enc_wspace + nenc_sep + r'\.' + quote(c)
    enc_space = enc_space + nenc_sep + quote(c)
    nenc_sep = '|'

# Ends the result of DO_translation() if (a part of) the text could not be
# translated.
#
failed_mark = "...unable to translate"


# The routine to actually sort out the translation of the text.
# This is NOT an object method, so that it can be called from "anywhere"
# This routine expects to get normal ("raw") text and will return the
# same.
# So *it* knows about URL encoding, so that the callers do not need to.
# It will split the incoming text (if necessary) into sub-texts of a
# length that Google translate can handle, then stitch them back
# together.
# The code tries to do such splitting at sentence boundaries (.<ws>) or
# failing that, at a word boundary (ws). If it can't do that it's
# en error.
#


def DO_translation(text, source, dest):     # source, dest are langs
    global enc_wspace, enc_space

# It seems that this incoming text may contain some EIT CR/LF sequences
# (see estring.cpp)
# So convert these to newlines now - they can end up being translated
# into other (displayed) characters
# Add any others to this list as required...
#
    for rpl in ("\xc2\x8a", "\xee\x82\x8a"):
        text = text.replace(rpl, "\n")

    if not text.strip():        # Nothing to translate
        return ''

    enc_text = quote(text)
    enc_len = len(enc_text)
    max = 7000              # Less than the actual ~7656 to 7707
    nsplit = int(enc_len / max) + 1
    bsize = int(enc_len / nsplit) - 10

# We need to step along the string finding the longest match within the
# limits that ends a sentence.  Or, if we can't find a sentence end, at
# the end of a word.
#
    si = 0
    ei = len(enc_text) - 1
    togo = ei
    check_end = True
    res = ''

    while True:
# The running endpos is the lesser of si+bsize and ei
#
        ri = ei
        if ri > (si + bsize):
            ri = si + bsize

        if togo <= max:
            this_encpart = enc_text[si:]
            this_sep = ''
            this_len = len(this_encpart)
        else:
            split_re1 = "(?:(.{1,%s})(%s))" % (bsize, enc_wspace)
            split_re1 = re.compile(split_re1)
            match = split_re1.search(enc_text, si, ri)
            if match is None:
                split_re2 = "(?:(.{1,%s})(%s))" % (bsize, enc_space)
                split_re2 = re.compile(split_re2)
                match = split_re2.search(enc_text, si, ri)
            if match is None:
                res += failed_mark
                break
            this_encpart = match.group(1)
            this_sep = unquote(match.group(2))
            this_len = len(this_encpart) + len(match.group(2))

# Translate the sub-text
#
        (failed, this_part) = PART_translate(this_encpart, source, dest)
        if failed:
            res += failed_mark
            break

# Append the translated sub-text and the discovered separator
#
        res += this_part + this_sep
        si += this_len
        togo -= this_len
        if togo <= 0:
            break

# Iff the remaining quoted length is less than twice bsize then lower
# bsize, so we can't(?) end up with a very small final part.
#
        if check_end and (togo < bsize * 2):
            bsize = int(bsize * 2.0 / 3.0)
            check_end = False

    return res.strip()

# ==================================================================
# Regular expressions to split off the [] or () properties from a
# description. Used by split_props().
#
# Make the props pattern usage depend on whether there is a [ within the
# first 12 characters or a ] within the last 12.
# For begin_props the last prop group must be [] (not ())
# For end_props the first prop group must be [] (not ())
#
# This will capture one whitespace from *after* the last prop, only if
# there is one.
#
# Also the compiled expression for the patterns.
#


# Patterns for matching [...] and (...)
# Interpolated into the working patterns using %s (so look out for them -
# do not confuse them with \s!)
#
sbk_prop = r'\[[^\]]*\]'     # Square brackets
par_prop = r'\([^\)]*\)'     # Parentheses

#
begin_props = r"""
^\s*                        # Strip any leading whitespace
(                           # Start all [] + () groups saving
 (?:                        # Start multi-groups
  (?:(?:%s|%s)\s*)          # Either grouping + whitespace
 )*                         # end a group - and repeat
 %s                         # last group - []
)                           # End all () or [] groups saving
\s*                         # Skip any intervening whitespace
(.*)                        # The real description
\s*$                        # Strip trailing whitespace to EOL
""" % (sbk_prop, par_prop, sbk_prop)
begin_matcher = re.compile(begin_props, flags=re.X | re.S)

end_props = r"""
^\s*                        # Strip any leading whitespace
(.*?)                       # The real description (? else it takes all)
\s*                         # Skip any intervening whitespace
(                           # Start all [] + () groups saving
 %s                         # first group - []
 \s*                        # Skip any intervening whitespace
 (?:                        # Start multi-groups
  (?:(?:%s|%s)\s*)          # Either grouping + whitespace
 )*                         # end a group - and repeat
 (?:\s*S\d+\s*Ep\d+)?       # UK ITV can have a trailing Sn Epn
)                           # End all () or [] groups saving
\s*$                        # Strip trailing whitespace to EOL
""" % (sbk_prop, sbk_prop, par_prop)
end_matcher = re.compile(end_props, flags=re.X | re.S)

# A string to use as a separator when the title and description are
# combined for a one-call translation.
# The idea is that it should be unchanged by the translation, but the
# code does attempt to handle things even if it is changed.
#
# Using "==========" or "&&&&&&&&&&" failed for some languages as only
# 9 of them came back, and with no following newline.
#
sepline = "**********"

# The actual code to translate the title and description.
#


# Some descriptions (e.g. UK Freeview) may contain "properties" in [] at
# the end.  And so [S,AD] (subtitles, audio-description) end up being
# translated (e.g. for en -> de [S,AD] -> [TRAURIG]).
# So strip any such trailers before sending for translation then append
# them to the result.
# Returns (properties in front, description, properties at the end).
#
def split_props(descr):
# Look for [ towards the beginning, to allow for an opening ()
    if '[' in descr[:12]:
        res = begin_matcher.findall(descr)
        if len(res) > 0:    # Only if findall succeeded
            (prop, desc) = res[0]
            return (prop, desc, '')
# Look for ] towards the end, to allow for UK ITV Sn Epn
    elif ']' in descr[-12:]:
        res = end_matcher.findall(descr)
        if len(res) > 0:    # Only if findall succeeded
            (desc, prop) = res[0]
            return ('', desc, prop)
    return ('', descr.strip(), '')


# The lines of "*"s in a translated text.
# The number of these may differ from that in sepline!
#
sep_matcher = re.compile(r"(?:^|\n)\s*\*{3,}[ \t]*(?:\n|$)")


# Translate a list of texts, none of them empty, in one call:
#   send sepline\n+text+\nsepline\n+text...
#   split what comes back at the lines of "*"s
# Returns None if it failed. If the separators did not survive the
# translation the result is not of the same length.
#
def translate_texts(texts, source, dest):
    if len(texts) > 1:
        text = "".join("\n" + sepline + "\n" + text for text in texts)[1:]
    else:
        text = texts[0]
    t_text = DO_translation(text, source, dest)
    if t_text.endswith(failed_mark):
        return None
    if len(texts) > 1:
        return [part.strip() for part in sep_matcher.split(t_text)[1:]]
    return [t_text]


# Translate a list of (title, description).
# This runs in a thread, so it must not touch the cache or a screen.
# Returns a list of (title, description, whether it was translated).
#
def translate_batch(events, source, dest):
    failed = (_("Translation error"), failed_mark, False)
    props = [split_props(descr) for (title, descr) in events]
    texts = []
    for (title, descr), (begin, desc, end) in zip(events, props):
        texts += [text for text in (title.strip(), desc) if text]
    if not texts:
        return [("", descr, True) for (title, descr) in events]

    t_texts = translate_texts(texts, source, dest)
    if t_texts is None:
        return [failed] * len(events)
    if len(t_texts) != len(texts):
        if len(events) > 1:     # Try it event by event...
            return [translate_batch([event], source, dest)[0] for event in events]
        t_texts = []            # ...or text by text
        for text in texts:
            part = translate_texts([text], source, dest)
            if part is None:
                return [failed]
            t_texts += part

    results = []
    for (title, descr), (begin, desc, end) in zip(events, props):
        t_title = t_texts.pop(0) if title.strip() else ""
        t_descr = t_texts.pop(0) if desc else ""
# The props will contain the "correct" trailing/whitespace
# But ignore them for an rtol language, as it will mess them up (may
# be messed up anyway, but no need to ensure it).
#
        if dest not in rtol:
            t_descr = begin + t_descr + end
        results.append((t_title, t_descr, True))
    return results


# As translate_batch(), but for any number of events: as many of them in one
# call as fit into it.
#
def translate_all(events, source, dest):
    results = []
    while events:
        size = count = 0
        for (title, descr) in events:
            size += len(quote(title + descr)) + 50      # 50: the separators
            if count and size > 6000:
                break
            count += 1
        part = translate_batch(events[:count], source, dest)
        results += part
        events = events[count:]
        if not part[0][2]:      # The services do not work, don't try the others
            results += [(_("Translation error"), failed_mark, False)] * len(events)
            break
    return results


# ==================================================================
# Put a translation into the cache.
#
def cache_translation(uref, t_title, t_descr, start, duration):
    global cache_saved
# Work out a timeout for the result.
# If we have a specific timeout (in hours) use it, but if this is 0 set
# the timeout to when the programme will leave the EPG.
# But even a specific timeout should not extend beyond programme
# validity.
# A recording playback may have a PlayBack begin time, which we want to
# use as a cache basis (its original start time being useless for
# this).
#
    if start is None:   # A non-native recording?
        to = int(time.time() + 10800)
    else:
        to = int(start + duration + 60 * config.epg.histminutes.getValue())
    if CfgPlTr.timeout_hr.getValue() > 0:
        limit = int(time.time() + 3600 * CfgPlTr.timeout_hr.getValue())
        if limit < to:
            to = limit
    if to <= time.time():   # A recording
        to = int(time.time() + 10800)
    AfCache.add(uref, (t_title, t_descr), abs_timeout=to)
    if abs(time.time() - cache_saved) > 1800:   # abs: the clock may be set after the start
        cache_saved = time.time()
        AfCache.save(cache_file)

# ==================================================================
# Create a reference key for the cache.
# Done in one place to ensure consistency.
# Not a class method as it is called from multiple classes
#


def make_uref(sv_id, sv_name, dest=None):
    name = str(sv_name).replace("\x86", "").replace("\x87", "")     # DVB emphasis codes
    return ":".join([dest or curr_dest, str(sv_id), name])


# ==================================================================
# The calls to the translation services can take many seconds, so they
# run in a thread and enigma2 stays usable.
# There is only one thread at a time, and only the newest job of each
# owner (a screen, its prefetch, the infobar) waits for it.
# So moving quickly through the EPG does not flood
# the services with requests for events nobody is looking at any more.
#
# All of this, except for work(), runs in the main thread.
#
waiting_jobs = {}       # owner -> (key, work, done)
running_key = None      # (owner, key) of the job in the thread


# Call work() in a thread and then done(result) in the main thread.
# The result is None if work() failed.
#
def run_job(owner, key, work, done):
    waiting_jobs.pop(owner, None)
    if running_key != (owner, key):     # Else it is on its way already
        waiting_jobs[owner] = (key, work, done)
        next_job()


def next_job():
    global running_key
    if running_key is not None or not waiting_jobs:
        return
    owner = next(iter(waiting_jobs))
    (key, work, done) = waiting_jobs.pop(owner)
    running_key = (owner, key)

    def worker():
        try:
            result = work()
        except Exception as e:
            print('[EPGTranslator-Plugin] translation, %s: "%s"' % (type(e).__name__, e))
            result = None
        reactor.callFromThread(job_done, done, result)

    reactor.callInThread(worker)


def job_done(done, result):
    global running_key
    running_key = None
    try:
        done(result)
    finally:
        next_job()


# Translate events, a list of (uref, title, description, start, duration),
# cache the results and call ready(results), see translate_batch().
#
def translate_events(owner, events, dest, ready):
    source = CfgPlTr.source.getValue()

    def work():
        return translate_all([(title, descr) for (uref, title, descr, start, duration) in events], source, dest)

    def done(results):
        if results is None:
            results = [(_("Translation error"), failed_mark, False)] * len(events)
        for (uref, title, descr, start, duration), (t_title, t_descr, complete) in zip(events, results):
            if complete:
                cache_translation(uref, t_title, t_descr, start, duration)
        ready(results)

    run_job(owner, events[0][0], work, done)


# The description of an event as it is shown and translated.
# This MUST match the code in EventViewBase.setEvent() to get extended
# That way we can use the same cache for both...
#
def join_descr(title, short, extended):
    if short == title:
        short = ""
    if short and extended:
        return short + '\n' + extended
    return extended or short or ""


# ==================================================================
# The translated Now/Next titles in the infobar.
# All skins get their events from EventInfo (session.Event_Now and
# session.Event_Next). So replace the title there, whatever the skin does
# with it.
# The original title is shown until the translation arrives.
#
orig_EventInfo_getEvent = None
infobar_sources = weakref.WeakSet()     # The EventInfo objects to update
infobar_events = {}     # The events to translate: uref -> see translate_events()
infobar_service = None  # The service of these events
infobar_timer = None    # Collects the events, and waits for the end of zapping
infobar_busy = False
infobar_pause = 0       # Don't try again before this time after a failure


class TranslatedEvent:
    def __init__(self, event, title):
        self.event = event
        self.title = title

    def getEventName(self):
        return self.title

    def __getattr__(self, name):    # Everything else is from the original
        return getattr(self.event, name)


def My_getEvent(self):
    event = orig_EventInfo_getEvent(self)
    if event and CfgPlTr.infobar.getValue():
        try:
            title = infobar_title(self, event)
            if title:
                return TranslatedEvent(event, title)
        except Exception as e:      # Never harm the infobar
            print('[EPGTranslator-Plugin] infobar, %s: "%s"' % (type(e).__name__, e))
            if CfgPlTr.showtrace.getValue():
                traceback.print_exc()
    return event


# The translated title of an event, or None if there is none (yet).
#
def infobar_title(eventinfo, event):
    global infobar_service
    infobar_sources.add(eventinfo)
    title = event.getEventName()
    dest = CfgPlTr.destination.getValue()
    if not title or not event.getEventId() or dest == CfgPlTr.source.getValue():
        return None
    ref = getattr(eventinfo, "_EventInfo__service", None)   # Set if it is not the current service
    if not isinstance(ref, eServiceReference):
        ref = eventinfo.navcore.getCurrentlyPlayingServiceReference()
    if not ref:
        return None
    name = ServiceReference(ref).getServiceName()
    uref = make_uref(event.getEventId(), name, dest)
    (t_title, t_descr) = AfCache.fetch(uref)
    if t_title is not None:
        return t_title

    if time.monotonic() >= infobar_pause:
        if infobar_service != (name, dest):
            infobar_service = (name, dest)
            infobar_events.clear()
        descr = join_descr(title, event.getShortDescription(), event.getExtendedDescription())
        infobar_events[uref] = (uref, title, descr, event.getBeginTime(), event.getDuration())
        if not infobar_busy and not infobar_timer.isActive():
            infobar_timer.start(1500, True)
    return None


# Translate the events of the infobar and the following ones.
#
def infobar_translate():
    global infobar_busy
    if infobar_busy or not infobar_events:
        return
    (name, dest) = infobar_service
    events = [event for (uref, event) in infobar_events.items() if AfCache.fetch(uref)[0] is None]
    infobar_events.clear()
    if not events:
        return
    events += upcoming_events(name, dest, {event[0] for event in events})
    infobar_busy = True
    translate_events("infobar", events, dest, infobar_ready)


# The next events of the current service that are not translated yet.
#
def upcoming_events(name, dest, known):
    service = NavigationInstance.instance.getCurrentlyPlayingServiceReference()
    if not service or service_refused() or not CfgPlTr.prefetch.getValue() or ServiceReference(service).getServiceName() != name:
        return []
    found = eEPGCache.getInstance().lookupEvent([EPG_OPTIONS, (service.toCompareString(), 0, int(time.time()), 1440)]) or []
    events = []
    for item in found[:CfgPlTr.prefetch.getValue() + 2]:    # 2: now and next
        event = list_event(item, name, dest)
        if event and event[0] not in known:
            events.append(event)
    return events


# An event of eEPGCache.lookupEvent() for translate_events(), or None if there
# is nothing to translate.
#
def list_event(item, name, dest):
    title = (item[epg_T] or "").strip()  # noqa: F821
    if not title or item[epg_B] is None:  # noqa: F821
        return None
    uref = make_uref(item[epg_I], name, dest)  # noqa: F821
    if AfCache.fetch(uref)[0] is not None:
        return None
    descr = join_descr(item[epg_T], item[epg_S], item[epg_E]).strip()  # noqa: F821
    return (uref, title, descr, item[epg_B], item[epg_D] or 0)  # noqa: F821


def infobar_ready(results):
    global infobar_busy, infobar_pause
    infobar_busy = False
    if not all(complete for (t_title, t_descr, complete) in results):
        infobar_pause = time.monotonic() + 300
    infobar_refresh()


# Let the infobar ask for its events again.
#
def infobar_refresh(configElement=None):
    for eventinfo in list(infobar_sources):
        eventinfo.changed((eventinfo.CHANGED_ALL,))


# Not for each step through the choices, but when the setup is saved.
#
CfgPlTr.destination.addNotifier(infobar_refresh, initial_call=False, immediate_feedback=False)
CfgPlTr.infobar.addNotifier(infobar_refresh, initial_call=False, immediate_feedback=False)


# ==================================================================
# We need to know where we are to find the files relative to this
# script.
#
plugin_location = os.path.dirname(os.path.realpath(__file__))

# -*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-
# Our classes
#


class TranslatorConfig(Setup):
    def __init__(self, session):
        # The language domain without a keyword: updatepot.sh searches the sources for its assignment.
        Setup.__init__(self, session, "TranslatorConfig", "Extensions/EPGTranslator", PluginLanguageDomain)
        self.setTitle(_("EPG Translator Setup - ") + EPGTrans_vers)
        CfgPlTr.timeout_hr.addNotifier(self.changeTimeout)

    def keyCancel(self):
        for x in self['config'].list:
            x[1].cancel()
        self.exit()

    def closeRecursive(self):
        self.keyCancel()

    def keySave(self):
        self.saveAll()
        self.exit()

    def exit(self):
        self.session.openWithCallback(self.close, TranslatorMain, None)

    def changeTimeout(self, configElement):
        AfCache.change_timeout(configElement.value)

    def __del__(self):
        CfgPlTr.timeout_hr.removeNotifier(self.changeTimeout)

# -*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-


class TranslatorMain(Screen, HelpableScreen):

# What the screen is to show: the key of an event or a text.
# A translation that arrives for anything else is outdated.
# This is a class variable as enigma2 removes those of the instance when
# the screen is closed.
#
    wanted = None

# The helptext for languages without a translation in the plugin, from
# the translation service. It is kept for re-use.
#
    helptext = {}

# ==================================================================
    def __init__(self, session, text):
        self.showsource = CfgPlTr.showsource.getValue()
        if self.showsource == "yes":
            size = MySD.tmyes
        else:
            size = MySD.tmno

        self.dict = {'size': size, 'plug_loc': plugin_location}
        self.skin = applySkinVars(MySD.TranslatorMain_skin, self.dict)
        self.session = session
        Screen.__init__(self, session)
        HelpableScreen.__init__(self)

        self.text = text
        self.hideflag = True
        self.refresh = False
        self.max = 1
        self.count = 0
        self.list = []
        self.eventName = ''

        self['from_lang'] = Label('')
        self['to_lang'] = Label('')
        self['timing'] = Label('')
        self['u_title'] = Label('')
        self['u_descr'] = ScrollLabel('')
        self['l_title'] = Label('')
        self['l_descr'] = ScrollLabel('')

        if self.showsource != "yes":
            self['l_title'].hide()
            self['l_descr'].hide()

# 'showVirtualKeyboard' is actually the Text key.
# Activated by including 'VirtualKeyboardActions' in the context list to
# ActionMap.
#
        AMbindings = {
         'ok': (self.get_text, _("Access text translator")),
         'cancel': (self.exit, _("Close plugin")),
         'down': (self.down, _("Scroll translated text down")),
         'up': (self.up, _("Scroll translated text up")),
         'red': (self.getEPG, _("Refresh EPG")),
         'green': (self.showInfo, _("Show plugin info")),
         'yellow': (self.clear_cache, _("Clear cache")),
         'blue': (self.hideScreen, _("Hide screen")),
         'menu': (self.config, _("Access plugin setup")),
         'info': (self.showInfo, _("Show plugin info")),
         'back': (self.toggle_trans, _("Toggle language")),
        }

# We need to know whether we are playing a recording as, if so, we do
# NOT want to activate the service-changing keys, nor programme text
# changes.
# We also don't need to set-up a ServiceEventTracker for a recording, as
# the even can't occur.
# The playback state is also needed for getEPG(), so save it.
# Do NOT use:
#   self.session.nav.getCurrentlyPlayingServiceOrGroup().isPlayback()
# as that isPlayback() is Vix-specific. So just replicate the code here.
#
        self.inPlayBack = "0:0:0:0:0:0:0:0:0" in self.My_Sref().toCompareString()

# Add the channel name.
        wintitle = _('EPG Translator')
        try:
            cur_serv = self.My_Sref().getServiceName()
            wintitle += " - " + cur_serv
        except Exception:
            pass
        self.setTitle(wintitle)

        if not self.inPlayBack:  # We can add in service-change keys
            AMbindings.update({
             'right': (self.rightDown, _("Next EPG event")),
             'left': (self.leftUp, _("Previous EPG event")),
             'zapdown': (self.zapDown, _("Zap down")),
             'zapup': (self.zapUp, _("Zap up")),
            }, description=_("EPG Translator Actions"))
# Also add the event tracker for changing service for not-in-Playback
# This means we can call getEPG() *after* the service changes, even
# if there may be a user prompt related to timeshift.
#
            self.__event_tracker = ServiceEventTracker(screen=self,
                  eventmap={iPlayableService.evTunedIn: self.__serviceTuned})

        self['actions'] = HelpableActionMap(self, ['EPGTranslatorActions'],
             AMbindings, -1)
        self.onLayoutFinish.append(self.onLayoutFinished)
        self.onClose.append(self.forget)

# For newer skins...
#
        self["key_blue"] = StaticText(_("Hide"))
        self["key_yellow"] = StaticText(_("Clear cache"))
        self["key_red"] = StaticText(_("Refresh EPG"))
        self["key_green"] = StaticText(_("Info"))
# Should create Menu and Back buttons here and use them....
# Also, can we fit in the OK button??? Move the clock somewhere else?
#
        self["key_ok"] = StaticText(_('Text input'))
        self["key_back"] = StaticText(_('Toggle language'))
        self["key_menu"] = StaticText(_('MENU'))


# ==================================================================
# Set the current country flags as the screen displays
#

    def onLayoutFinished(self):
        source = CfgPlTr.source.getValue()
        if source == "auto":
            source = _("Original")
        if self.showsource == 'yes':
            self['from_lang'].setText(source)
            dest_w = 'to_lang'
        else:
            dest_w = 'from_lang'
        self[dest_w].setText(get_lang(curr_dest))

# I think self.text is always None, but leave this here anyway.
        if self.text is None:
            self.getEPG()
        else:
            self.translateEPG(self.text, '')
        return

# ==================================================================
# The screen is closed: ignore a translation that is still on its way.
#
    def forget(self):
        self.wanted = None

# ==================================================================
# When the service changes, get the EPG for it.
# And update the channel name.
#
    def __serviceTuned(self):
        wintitle = _('EPG Translator')
        try:
            cur_serv = self.My_Sref().getServiceName()
            wintitle += " - " + cur_serv
        except Exception:
            pass
        self.setTitle(wintitle)
        self.getEPG()

# ==================================================================
# Get the ServiceRef for the current object
# We do this in several places
#
    def My_Sref(self):
        service = self.session.nav.getCurrentService()
        info = service.info()
        return eServiceReference(info.getInfoString(iServiceInformation.sServiceref))

# ==================================================================
# Bound to OK key. Request text (via a VirtualKeyBoard) to translate.
#
    def get_text(self):
        self.session.openWithCallback(self.translateText, VirtualKeyBoard, title=_('Text Translator:'), text='')

# ==================================================================
# Clear the cache of all items
#
    def clear_cache(self):
        AfCache.purge()
        AfCache.save(cache_file)
        self.session.open(MessageBox, _('Cache cleared'), MessageBox.TYPE_INFO, close_on_any_key=True)

# For both translate* calls we strip() any text we are given (consistency)

# ==================================================================
# Translate the text (entered via a VirtualKeyboard)
# and display it
#
    def translateText(self, text):
        if not text or text == '':      # Don't translate nothing
            return

        text = text.strip()
        self.setTitle('Text Translator')
# Set the time field to something useful.
# It is just a text label.
#
        self['timing'].setText(_("On-line translation"))
        source = CfgPlTr.source.getValue()
        dest = curr_dest
        self.wanted = key = (dest, text)

        def done(newtext):
            if self.wanted == key:
                self.showTexts('', text, '', newtext or failed_mark)

        self.showTexts('', text, '', _("Translating..."))
        run_job(id(self), key, lambda: DO_translation(text, source, dest), done)

# ==================================================================
# Show the original and the translated text
#
    def showTexts(self, title, descr, t_title, t_descr):
        if self.showsource == 'yes':
            self['u_title'].setText(title)
            self['u_descr'].setText(descr)
            self['l_title'].setText(t_title)
            self['l_descr'].setText(t_descr)
        else:
            self['u_title'].setText(t_title)
            self['u_descr'].setText(t_descr)
            self['l_title'].setText("")
            self['l_descr'].setText("")

# ==================================================================
# Translate the text of an EPG description
# and display it
#
    def translateEPG(self, title, descr):

        if title is None:
            title = ''
        else:
            title = title.strip()
        if descr is None:
            descr = ''
        else:
            descr = descr.strip()
        if (title == '') and (descr == ''):  # No EPG for this channel
            self.wanted = None
            self['timing'].setText('')
            self.showTexts('', '', '', _("Press red button to refresh EPG"))
            return

# We might not have set epg_B for a recording, so this will drop to the
# exception. Also, add begin/duration spacing newlines here, so there
# are none if we hit the exception.
#
        try:
            begin = time.strftime("%a %Y-%m-%d %H:%M", time.localtime(int(self.event[epg_B])))  # noqa: F821
        except Exception:
            begin = ''
        if self.event[epg_D] > 0:  # noqa: F821
            plen = (int(self.event[epg_D]) / 60)    # mins  # noqa: F821
            if plen >= 60:
                hr = int(plen / 60)
                plen -= 60 * hr
                duration = "%dh %dm" % (hr, plen)
            else:
                duration = "%dm" % (plen)
        else:
            duration = ''
# begin + duration is always shown untranslated in its own field
#
        self['timing'].setText(begin + " - " + duration)

# Check whether we already have the translation.
#
# If we are playing back a recording we'll have set epg_I to its path
# file_info and epg_N to the title, or "Recording"
#
        self.wanted = uref = make_uref(self.event[epg_I], self.event[epg_N])  # noqa: F821
        (t_title, t_descr) = AfCache.fetch(uref)
        if t_descr is not None:
            self.showTexts(title, descr, t_title, t_descr)
            self.prefetch()
            return

        try:
            start = self.event[epg_PB]
        except Exception:
            start = self.event[epg_B]  # noqa: F821

        def ready(results):
            if self.wanted == uref:
                (t_title, t_descr, complete) = results[0]
                self.showTexts(title, descr, t_title, t_descr)
                if complete:
                    self.prefetch()

        self.original = (title, descr)
        self.showTexts(title, descr, _("Translating..."), '')
        translate_events(id(self), [(uref, title, descr, start, self.event[epg_D])], curr_dest, ready)  # noqa: F821

# ==================================================================
# Translate the next events in advance, all of them in one call.
# Nothing to do as long as the next one is in the cache.
#
    def prefetch(self):
        items = self.list[self.count + 1:self.count + 1 + CfgPlTr.prefetch.getValue()]
        if not items or service_refused() or not list_event(items[0], items[0][epg_N], curr_dest):  # noqa: F821
            return
        events = [list_event(item, item[epg_N], curr_dest) for item in items]  # noqa: F821

        def ready(results):
# The user may have moved on to one of these events in the meantime.
            if self.wanted is not None and id(self) in waiting_jobs:
                (t_title, t_descr) = AfCache.fetch(self.wanted)
                if t_descr is not None:
                    del waiting_jobs[id(self)]
                    self.showTexts(self.original[0], self.original[1], t_title, t_descr)
                    self.prefetch()

        translate_events((id(self), "prefetch"), [event for event in events if event], curr_dest, ready)

# ==================================================================
# Populate the EPG data in self.list from the box's internal EPG cache
#

    def getEPG(self):
        self.max = 1
        self.count = 0      # Starting point in list
        self.list = []

# If we are in playback then there is no EPG cache related to it
# But some fields are still valid/consistent for an individual recording.
#
        if self.inPlayBack:
            ssn = self.session.nav
            service = ssn.getCurrentService()
            info = service.info()
            curEvent = info.getEvent(0)     # 0 == NOW, 1 == NEXT

# A downloaded file (from iPlayer - any mp4?) appears to have no
# curEvent, so cater for this.
# Set some default fields in case we fail for any reason...
#
            eventID = None
            short = ""
            extended = "Description unavailable"
            ename = "Unknown title"
            Servname = "Recording"
            dur = 0
            rec_began = None
            play_began = None
            if curEvent:
                try:
                    eventID = curEvent.getEventId()
                except Exception:
                    pass
                try:
                    short = curEvent.getShortDescription()
                except Exception:
                    pass
                try:
                    extended = curEvent.getExtendedDescription()
                except Exception:
                    pass
                try:
                    ename = curEvent.getEventName()
                except Exception:
                    pass
                Servname = ename
                try:
                    dur = curEvent.getDuration()
                except Exception:
                    pass
# Approximate start time of playback
# The getPlayPosition is in units of 1/90000s
# BUT a playback has TWO start times.
#   The start of the original recording (-> epg_B)
#   The start of the playback (needed for cacheing timeout)
#
                try:
                    seek = service.seek()
                    secs_in = seek.getPlayPosition()[1] / 90000
                    play_began = int(time.time() - secs_in)
                except Exception:
                    pass
                try:
                    rec_began = curEvent.getBeginTime()
                except Exception:
                    pass

            if eventID is None:
# Generate another unique ID instead.
                try:
                    path = ssn.getCurrentlyPlayingServiceOrGroup().getPath()
                    finfo = os.stat(path)
                    eventID = str(finfo.st_dev) + ":" + str(finfo.st_ino)
                except Exception:
                    eventID = str(int(time.time()))

# Create a list of the correct size with all elements None
#
            pbinfo = [None] * (len(EPG_OPTIONS) - 1)    # Ignoring X
            pbinfo[epg_I] = eventID  # noqa: F821
            pbinfo[epg_S] = short  # noqa: F821
            pbinfo[epg_E] = extended  # noqa: F821
            pbinfo[epg_T] = ename  # noqa: F821
            pbinfo[epg_N] = Servname  # noqa: F821
            pbinfo[epg_D] = dur  # noqa: F821
            pbinfo[epg_B] = rec_began  # noqa: F821
            if play_began is not None:
                pbinfo.append(play_began)   # epg_PB - and extra
            self.list = [tuple(pbinfo)]
        else:
# We'll get the same EPG (for the current channel) as would be displayed
# So we start at config.epg.histminutes before now.
# We'll remember everything returned by lookupEvent()
#
            t_now = int(time.time())
            epg_base = t_now - 60 * int(config.epg.histminutes.getValue())
            epg_extent = 1440 * 14    # Get up to 14 days from now (minutes)
            test = [EPG_OPTIONS, (self.My_Sref().toCompareString(), 0, epg_base, epg_extent)]
            epgcache = eEPGCache.getInstance()
            self.list = epgcache.lookupEvent(test)
            self.max = len(self.list)
# Update the starting point to the currently running service, which will be
# the last one before one with a future starting time
#
            for i in list(range(1, len(self.list))):
                if self.list[i][epg_B] > t_now:  # noqa: F821
                    break
                self.count = i
# Get the display going...
        self.showEPG()
        return

# ==================================================================
# Get the text and translate it for display
#
    def showEPG(self):
        try:
            self.event = self.list[self.count]
            title = self.event[epg_T]  # noqa: F821
            short = self.event[epg_S]  # noqa: F821
            extended = self.event[epg_E]  # noqa: F821
            self.refresh = False
        except Exception:
            title = ''
            short = ''
            extended = ''
            self.refresh = True

        self.translateEPG(title, join_descr(title, short, extended))

# ==================================================================
    def leftUp(self):
        self.count -= 1
# Don't wrap....
        if self.count == -1:
            self.count = 0
        self.showEPG()

# ==================================================================
    def rightDown(self):
        self.count += 1
# Don't wrap....
        if self.count == self.max:
            self.count = self.max - 1
        self.showEPG()

# ==================================================================
    def up(self):
        self['u_descr'].pageUp()
        self['l_descr'].pageUp()

# ==================================================================
    def down(self):
        self['u_descr'].pageDown()
        self['l_descr'].pageDown()

# ==================================================================
    def zapUp(self):
        if InfoBar and InfoBar.instance:
            InfoBar.zapUp(InfoBar.instance)

# ==================================================================
    def zapDown(self):
        if InfoBar and InfoBar.instance:
            InfoBar.zapDown(InfoBar.instance)

# ==================================================================
    def showInfo(self):
# Display the help in the language of enigma2.
#
        text = _("""Inside Plugin:
Left <-> Right : <-> +- EPG Event
Ok : enter text to translate
Bouquet : +- Zap
Menu : Setup
Blue: Hide screen
Yellow: Clear cache
Red: Refresh EPG
Back: Toggle primary/alternate language""")

# Get it from the translation service if the plugin does not have it.
#
        e2_lang = language.getActiveLanguage().split('_')[0]
        if e2_lang == 'en' or not text.startswith("Inside Plugin:"):
            self.openInfo(text)
        elif e2_lang in self.helptext:
            self.openInfo(self.helptext[e2_lang])
        else:
            def done(newtext):
                if newtext and not newtext.endswith(failed_mark):
                    self.helptext[e2_lang] = newtext
                    self.openInfo(newtext)
                else:
                    self.openInfo(text)

            run_job("help", e2_lang, lambda: DO_translation(text, 'en', e2_lang), done)

    def openInfo(self, text):
        if getattr(self, "execing", False):     # Not closed or below another screen by now
            text = _("EPG Translator version: ") + EPGTrans_vers + "\n\n" + text
            self.session.open(MessageBox, text, MessageBox.TYPE_INFO, close_on_any_key=True)

# ==================================================================
    def toggle_trans(self):

        global curr_dest
        if curr_dest == CfgPlTr.destination.getValue():
            curr_dest = CfgPlTr.alternate.getValue()
        else:
            curr_dest = CfgPlTr.destination.getValue()
        if self.showsource == 'yes':
            dest_w = 'to_lang'
        else:
            dest_w = 'from_lang'
        self[dest_w].setText(get_lang(curr_dest))
        self.showEPG()

# ==================================================================
    def config(self):
        self.session.openWithCallback(self.exit, TranslatorConfig)

# ==================================================================
    def hideScreen(self):
        try:
            with open('/proc/stb/video/alpha', 'w') as f:
                count = 40
                while count >= 0:
                    if self.hideflag:
                        wv = count      # 40 -> 0
                    else:
                        wv = 40 - count  # 0 -> 40
                    f.write('%i' % (config.av.osd_alpha.getValue() * wv / 40))
                    f.flush()               # So it does something
                    count -= 1
        except (OSError, AttributeError, KeyError):  # No alpha control on this box/image
            if self.hideflag:
                self.hide()
            else:
                self.show()
        self.hideflag = not self.hideflag

# ==================================================================
    def exit(self):
        if self.hideflag is False:
            try:
                with open('/proc/stb/video/alpha', 'w') as f:
                    f.write('%i' % config.av.osd_alpha.getValue())
            except (OSError, AttributeError, KeyError):
                pass
        self.close()

# -*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-*-
# Code to link into EventView windows to allow them to be translated by
# pressing the Text key.
#


##################################################################
# The original values of functions we intercept
#
orig_EVB__init__ = None
orig_EVB_setEvent = None

# ==================================================================
# Code to toggle whether we are translating.
# Bound to Text in any EventView screen.
#


def EPGTr_ToggleMode(self):
    self.EPGTr_translating = not self.EPGTr_translating

# We need to update the event text - its translation state has changed.
# So we set the event to the current event.
# So we call setEvent(), which should now be My_setEvent() but we still
# call setEvent() in case some other plugin has intercepted the call as
# well.
#
    self.setEvent(self.event)

# ==================================================================


# The screen is closed: ignore a translation that is still on its way.
#
def EPGTr_forget(self):
    self.EPGTr_wanted = None


def EPGTr_ToggleView(self):
    global curr_dest
    if curr_dest == CfgPlTr.destination.getValue():
        curr_dest = CfgPlTr.alternate.getValue()
    else:
        curr_dest = CfgPlTr.destination.getValue()
    self.setEvent(self.event)

# ==================================================================
# The code to handle the text that will be displayed.
# This is an extension to the EventViewbase.setEvent().
#


def My_setEvent(self, event):
    global orig_EVB_setEvent

# First, call the original code
#
    orig_EVB_setEvent(self, event)
    self.EPGTr_wanted = None    # Ignore a translation of the previous event

# If we aren't translating then we have nothing more to do...
#
    if not self.EPGTr_translating:
        return

# ... but if we are translating we need to change the text which
# the orig_EVB_setEvent() call above has set.
# As long as there is an event...
#
    if event is None or not hasattr(event, 'getEventName'):
        return

# Do we already have the translation for this lang/eventID/Service?
# If so, just use what we already have.
# NOTE that a playback of a programme with no Info (e.g. an Iplayer
# download) won't get here (since no EventView window appears).
# A playback of a recording will, and has valid getEventId() and
# getServiceName() results.
#
    uref = make_uref(event.getEventId(), self.currentService.getServiceName())
    (t_title, t_descr) = AfCache.fetch(uref)
    if t_descr is not None:
        show_in_EventView(self, t_title, t_descr)
        return

# Not there...
# You may need to lookup in EventBase.setEvent to see how these fields
# are used and so how you can get the text to translate.
# On all distros (ATV PLi Vix eight):
#   o The current descr will have been put into the
#     self["FullDescription"] ScrollLabel object in all distros.
#   o The current title will have been set as the Title
#
# So get them from there and translate them, the original text stays until
# the translation arrives.
# Where the translations actually needs to be installed is
# version-dependent - see show_in_EventView().
#
    title = self.getTitle().strip()
    descr = self["FullDescription"].getText().strip()
    self.EPGTr_wanted = uref

    def ready(results):
        if self.EPGTr_wanted == uref:
            show_in_EventView(self, results[0][0], results[0][1])

    translate_events(id(self), [(uref, title, descr, event.getBeginTime(), event.getDuration())], curr_dest, ready)


def show_in_EventView(self, t_title, t_descr):
# We have a set of translations now.
# Different skins use different fields for these data, so
# populate both for each.
#
# What needs to be set is distro-dependent
#
#    self["what"]            set to              distro
#   epg_description         title + extended    All
#   epg_eventname           title               Vix, PLi
#   summary_description     extended            Vix
#   FullDescription         extended            All
#   setTitle()              title               All
#
# If the right-to-left handling of the source and destination differ
# prepending a newline to the description seems to help.
#
    if (curr_dest in rtol) != (CfgPlTr.source.getValue() in rtol):
        sep = "\n"
        t_descr = "\n" + t_descr
    else:
        sep = "\n\n"

    if "epg_description" in self:
        self["epg_description"].setText(t_title + sep + t_descr)
    if "epg_eventname" in self:
        self["epg_eventname"].setText(t_title)
    if "summary_description" in self:
        self["summary_description"].setText(t_descr)
    if "FullDescription" in self:
        self["FullDescription"].setText(t_descr)
    self.setTitle(t_title)

# ==================================================================
# Intercepting code for EventViewBase __init__()
# We add an ActionMap for text key binding.
#


def My_EVB__init__(self, *args, **kwargs):
    global orig_EVB__init__

# First, call the original code
#
    orig_EVB__init__(self, *args, **kwargs)

# Add the bits to get a Text key handler for EventViewBase
# We create our own ActionMap. The VirtualKeyboardActions contexts only
# defines a Text key (convenient!) and calls it "showVirtualKeyboard".
#
    which = "EPGTrans"
    self[which] = ActionMap(["EventViewActions"], {
        "text": self.EPGTr_ToggleMode,
        "back": self.EPGTr_ToggleView})
    self[which].setEnabled(True)
    self["key_text"] = StaticText(_("Toggle translation"))
    self["key_back"] = StaticText(_("Toggle language"))

# Start each EventView in the user-chosen translate mode
#
    self.EPGTr_translating = CfgPlTr.start_EV_trans.getValue()
    self.onClose.append(self.EPGTr_forget)


# ==================================================================
# Start-up links (see PluginDescriptor defs)
# This gets the current setting of functions we intercept
# (EventViewBase.__init__ EventViewBase.setEvent)
# and saves them (so they may be called by our interceptor) and replaces
# them with my "added-handler".
# We also add our additional handlers to EventViewBase
#
autostart_init_done = False


def autostart(reason, **kwargs):
    global orig_EVB__init__, orig_EVB_setEvent, orig_EventInfo_getEvent, infobar_timer, cache_saved
    global autostart_init_done      # Otherwise we create a local one

# We only want to do this when starting (reason == 0)
# AND we only want to do it once (although we will probably only get
# called once with reason 0).

    if reason != 0:     # enigma2 stops
        AfCache.save(cache_file)
        return
    if autostart_init_done:
        return

# Note that we will have done it.
#
    autostart_init_done = True

# Intercepted for additional code
#
    orig_EVB__init__ = EventViewBase.__init__
    EventViewBase.__init__ = My_EVB__init__
    orig_EVB_setEvent = EventViewBase.setEvent
    EventViewBase.setEvent = My_setEvent

# Added methods
#
    EventViewBase.EPGTr_ToggleMode = EPGTr_ToggleMode
    EventViewBase.EPGTr_ToggleView = EPGTr_ToggleView
    EventViewBase.EPGTr_forget = EPGTr_forget
    EventViewBase.EPGTr_wanted = None

    AfCache.load(cache_file)
    cache_saved = time.time()

# The infobar
#
    infobar_timer = eTimer()
    infobar_timer.callback.append(infobar_translate)
    orig_EventInfo_getEvent = EventInfo.getEvent
    EventInfo.getEvent = My_getEvent
    EventInfo.event = property(My_getEvent)


# ==================================================================
# Where the Plugin starts when invoked via Plugins
#
def main(session, **kwargs):
    session.open(TranslatorMain, None)
    return

# ==================================================================


def Plugins(**kwargs):
    return [
     PluginDescriptor(name=_('EPG Translator'), description=_('Translate your EPG'), where=[PluginDescriptor.WHERE_PLUGINMENU], icon='plugin.png', fnc=main),
     PluginDescriptor(name=_('EPG Translator'), description=_('Translate your EPG'), where=[PluginDescriptor.WHERE_EXTENSIONSMENU], fnc=main),
     PluginDescriptor(name=_('EPG Translator'), description=_('Translate your EPG'), where=[PluginDescriptor.WHERE_EVENTINFO], fnc=main),
     PluginDescriptor(name=_('EPG Translator'), description=_('Translate your EPG'), where=[PluginDescriptor.WHERE_AUTOSTART], fnc=autostart)
    ]
