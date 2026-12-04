"""
Nombres de pila comunes en Colombia (sin tildes, en minúscula), con diminutivos usuales.

Lo usa ventas_service._primer_nombre: el saludo de los mensajes a agentes lleva el nombre solo si es uno
de estos. Así un perfil de WhatsApp con el nombre del negocio («Projency», «Mevpropiedadraiz», «Guía
Propiedad Raíz») no termina en «Hola Projency»: queda «Hola colega». Agregar nombres aquí es seguro.
"""

NOMBRES = frozenset("""
aaron abel abelardo abigail abraham ada adela adelaida adelina adolfo adrian adriana agustin agustina aida aide
aidee alba albeiro alberto albert alcides aldemar aldrin alejandra alejandro aleja alejo alex alexa alexander
alexandra alexis alfonso alfredo alicia alirio alix alma alvaro amalia amanda amelia amparo ana anabel anais
andrea andres andrey angel angela angelica angie ani anita antonia antonio arcesio ariel arley armando arnold
arturo astrid aurora aurelio avelina beatriz belen benjamin berenice berta bertha betty bibiana blanca brayan
brenda bryan camila camilo candelaria carina carla carlos carmen carmenza carol carolina caroline caro
catalina cata caterine catherine cathy cecilia celia cesar cielo clara clarita claudia claudio clemencia
connie consuelo cris cristhian cristian cristina cristobal christian dagoberto daisy dalia damaris dana daniel
daniela danilo dario darlin dary david deisy delia diana diego dilia dora doris duvan edgar edilma edison
eduardo edwin elena eliana elias elisa elizabeth elkin elsa elvia emilio emilia emma emmanuel enrique erika
ernesto esperanza esteban estefania estela estella estrella eugenia eva evelin evelyn fabian fabio fanny
federico felipe fernanda fernando flor flora francisco franco freddy gabriel gabriela gerardo german
gilberto gina giovanna giovanni gisela gladis gladys gloria graciela guillermo gustavo hector helena heli
henry hernan hernando hilda horacio hugo humberto ignacio ilda ines ingrid irene iris isa isabel isabela
isaac isalen ismael israel ivan ivonne jacobo jaime jairo janeth jaqueline javier jefferson jenifer jenny
jessica jesus jhon jhonatan joaquin johan johana johanna john jonathan jorge jose josefina juan juana
juanita juancho juanda juango judith julia julian juliana julieth julio karen karina katalina katerine
katherine kathleen katia kelly laura leidy leonardo leonor leticia lida liliana lilliana lina lis lisandro
lorena lore lourdes lucas lucia lucy luis luisa luz luzma luzmila magaly manuel manuela mar marcela marcelo
marco marcos margarita margoth maria mariana maribel maricela marina mario marisol maritza marjorie marlen
marleny marta martha martin maryluz mary mateo matias mauricio maximiliano mayra melissa mercedes michael
michelle miguel milena miriam mireya monica myriam natalia nataly nathaly naty nelly nelson nestor nicolas
nidia nidya nohemi nora norma norha nubia nury ofelia olga omaira omar orlando oscar osvaldo pablo pamela
paola pao patricia paula paulina pedro piedad pilar pili rafael ramiro ramon raquel raul rebeca reinaldo
ricardo roberto rocio rodrigo rogelio rosa rosalba rosana rosario rosmary ruben ruth sabrina salome samuel
sandra santiago sara sebastian sergio silvana silvia simon sofia sol sonia stella stefany stephanie susana
sylvia tatiana teresa tomas valentina valeria vanessa vero veronica vicky victor victoria viviana walter
wilmar wilson william ximena yaneth yenifer yeny yesica yolanda yuliana yully zully
""".split())
